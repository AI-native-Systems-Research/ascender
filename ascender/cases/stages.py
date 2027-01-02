"""Running a case, one stage at a time (plan Phase 4).

    Open -> Plan -> Plan review -> Run -> Draft answer -> Verdict
         -> Action -> Follow-up -> Close

Action and Follow-up are in ascender.cases.action and ascender.cases.followup
(Phase 6). A case closes after Verdict for "nothing to do" and "can't
tell", after Action for an issue or question (once filed) or a rejected
action, and after Follow-up for a shipped change.

Each step is a fresh agent session: it reads the case, does one thing,
writes back and stops. Every step here is safe to run twice: a step that
already ran does nothing. Every human choice names who, when and where it
came from (chat or the inbox), and is an event.

Who writes each ledger field:

    goal                                Open (Phase 3 already sets it)
    predicted gain, side effects        Plan; frozen when the owner approves it
    each approval                       when given; launch approvals copied
                                        from the runtime after every step
    time and cost per launch, by rung   after each launch; cost is the plan's
                                        estimate, marked "not measured"
    conditions, evidence links,
    workaround flag                     Verdict
    measured gains                      Phase 6 (production, the follow-up)
                                        and Phase 7 (sim2real)

A case can't reach Verdict with one of these empty unless a reason is
recorded for it.

**Open.** The case's component picks the repo (`repos.yaml`). A checkout is
made at the commit the pool runs, in `worktrees/<case>/<repo>`, and the
study in `cases/<case>/studies/<case id>`. A commit that was not recorded,
or was only inferred, is a blind spot: an inbox item asks the owner and
Open waits. A commit the local clone lacks is fetched by its sha from the
clone's `origin` (a read from the code host: it adds objects only, moves no
branch and changes no setting; ascender.checkouts), and a repo with no
clone but a `url:` in repos.yaml is cloned into Ascender's own folder
(ascender.cases.versions). Both may run unattended. Only when that fails
(no network, no access, the code host has no such commit, no url) does an
inbox item ask the owner, and Open waits.

**Plan.** The investigation skill writes the study's `plan.md`. Its
section `## Case ledger` holds one YAML block, read here:

    rung: 1 | 2 | 3
    rung_why: why this rung, in plain words
    predicted_gain: what the change should gain (or "none: <why>")
    side_effects_to_watch: [metric or behaviour, ...]
    cost_estimate: what each launch costs, and the time ("none" at rung 1)
    sim_check:              # rung 2: each setting, and the simulator check's answer
      - {setting: <name>, answer: "yes"}   # optional value: <the value it would set>,
                                            # checked against what BLIS was tested on
    rung3_case:             # rung 3, config-only cases: G6's case (ascender.cases.rung3)
      kind: config
      problem: {measured: true, summary: ..., evidence: [<file in the study>]}
      setting: {name: ..., link: ..., evidence: [<file in the study>]}
      goal: {pool: <pool id>, id: <goal id>, predicted_gain: ...}
      side_effects: [...]
      cost: {estimate: ..., amount: <number>, unit: GPU-hours}
      measure: {metric: ttft | tpot | e2e, stat: p50 | p90 | p95 | p99 | mean}
      algorithm: {name: <sim2real name>, image: <the shipped EPP image>}
    gain_check:             # optional: how the follow-up measures the gain
      {goal: <goal id>, change: "-10%", holds_if: "-5%"}
                            # or, for the pool's waste (ascender.cases.followup):
                            # {goal: waste, entry: HL-002, change: "-50%"}
                            # (unit: when the entry has more than one figure)
    methods: [<method>, ...]  # optional: the methods the plan's go covers
                            # (the template's, or saved-data; LOOP_STEP_METHODS)
    loop_limits:            # optional: the cheap loop's limits for this round
      {steps: <0 or more>, captures: <0 or more>}
                            # (the loop runs only when the plan names both
                            # methods and loop_limits; it uses the smaller of
                            # these and cluster.yaml's guide.loop_limits)

Drafting a plan may run unattended; it launches nothing. The plan's go
card goes to the inbox.

**The scope is fixed at the go** (one round = one plan.md = one go). At
every approval, the owner's or the standing rule's, plan.md is copied to
plan.approved.md beside it (the go records only its hash). Everything above
`## Step log`, and the `## Case ledger` block, is the plan's scope: the
question, methods, rung, loop limits, predicted gain and side effects
(FROZEN). check_scope compares it with the copy before each step of the
cheap loop (ascender.cases.loop, which adds the step log's entries) and
before the draft answer, and refuses a change: a scope change needs a new
round, with a new plan and its own go. The step log may grow. A plan approved before the copy was kept is
not checked, and the check says so. When a study that had not ended is used
again for a new round, its copy is kept, never written over: as
plan.approved-round-N.md (set_aside_round), plan.approved-sent-back-N.md
(sent back at the run's go) or plan.approved-rebaselined-DAY.md (a
re-baseline), with -2, -3 ... when that name is taken (free_copy_name);
plan.history's row names where it went.

**Used once.** A go that is not a launch is checked by groundwork, then a
`go-used` event is written before it is acted on; a second use is refused
(ascender.seams.approvals).

**Under the owner's standing rule** (findings guide design, owner
2026-11-25; ascender/standing_rule.py decides what qualifies, nothing here
does). With the rule on:

- Plan: the plan is approved by Ascender itself, with no go card and no
  inbox item (record_plan). Its approval is used once (the study's runtime
  database, `rule_goes`), and recorded on the case (plan.approved and
  approvals[]), and as a `plan-approved` event, each with source
  `standing-rule`, who `ascender`, and the event that turned the rule on. A
  plan carded before the rule was on is approved the same way the next time
  record_plan runs, and its old item is marked superseded.
- Draft answer: the same, then the draft is copied to final (draft_ready).
- The owner's say comes first (_owner_said): bytes the owner sent back
  (plan rework or deny, a draft returned), or an item they answered whose
  answer waits for `ascender inbox apply`, are never approved under the
  rule; they ask as before, and apply acts on the answer.
- A simulator run under the cost limit (cluster.yaml `guide.free_run_limit`)
  is approved by the runtime under the rule (ask_launch), then launched;
  one simulator run at a time still holds, so a busy machine leaves it
  approved and not launched yet, for `ascender approvals --start-approved`.
  launch() re-checks the rule before it starts one: turned off, or the run
  no longer under the limit, refuses it (prepare again, and ask the owner).
  The rule starts one simulator run per finding; a second one asks
  (standing_rule.py, "One run per finding").
- Anything else asks the owner as before: a launch over the limit, with no
  estimate or no limit set, a launch that is not a simulator run, rung 3,
  filing an issue. A launch's go card now says what the run costs, why it
  asks, and the past runs' costs in one line (also with the rule off).

With the rule off (the default), every step is exactly as before.
review_plan and finalize are the owner's path and still take only chat,
inbox or ui.

**"Change the plan" at the run's go** (findings guide design, owner
2026-11-25: "Change the plan takes a note; Ascender redrafts the plan on
the next run"; owner question bc). The owner may send an approved plan back
(review_plan, rework) while no run was approved or started under it
(plan_changeable). The approval moves into the plan's history, the study
goes back to planning, the finding's open launch items are marked
superseded, and the finding goes back to Plan with a `plan-reworked` event
(after_approval true). Only someone present sends it back (chat or the
page, never unattended); approve, edit and deny still need Plan review.
Those very bytes are never approved under the rule again (_owner_said),
and a run prepared before the send-back is never asked for, approved or
started (not_from_an_old_plan).

**"Can't tell" asks the owner.** A "can't tell" result always asks the
owner what would answer it and whether to try again (findings guide
design, owner 2026-11-25). So an unattended session may not give the
verdict "cant-tell": verdict() refuses it (unattended.Refused) before
any verdict is written, asks the owner itself (_ask_cant_tell: a try-again
item, once), and the finding stays at Verdict until the owner answers. The
try-again item (ask_try_again; owner, 2026-12-02: a blind spot asks only for
a fact, so a yes/no had no way to be answered) offers supply (the fact; the
verdict is given again with it), try-again (the round is set aside, as a
reopen does, and the finding goes back to Open; the new plan asks for its
own go) and end (closed as "can't tell from here"). Every other level, and
"cant-tell" with the owner there, is as before, with the rule on or off.

**Leads** (the cheap-loop plan, phase 3; ascender.cases.leads). Each
finding keeps one list of where to look, in cases/ID/leads.json, and it
carries over from round to round. A try-again or blind-spot item shows
the list as it is when it is asked. On try-again, the new round's question
stays short: the owner's note, else the top open lead, else the lead the
question was about (try_again_text); the list itself carries the rest. "pin lead N" or "veto lead N" in the owner's
note (a try-again, a plan sent back or edited) pins or vetoes that lead.

**The exits** (the cheap-loop plan, phase 5; ascender.cases.exits). With a
leads list, ask_value and ask_try_again ask the owner a fact only once
every lead is ruled in, ruled out, set aside or blocked, no lead the
session may run is open, and the question is about a lead blocked
needs-person; the item shows the list and what each step found. A question
at Open about the checkout asks as before. escalate leaves a rung 1 study
for a Spotlights search, a simulator run or a rung 3 hand-off as a new
round (set_aside_round, then back to Plan with `escalation` on the
finding), each only when its conditions hold; record_plan checks the new
plan against it, and a Spotlights round's plan is never approved under the
standing rule. An idea the simulator can't model, with no rung 3 hand-off,
is named as untested (exits.untested), and draft_ready refuses a draft
that does not name it. It also refuses the draft of a simulator round that
does not carry, word for word, each warning sim_check gave its exit (a
value outside the ones BLIS was tested on), and the draft of any rung 2
round that does not carry each warning sim_check gave the plan's settings
(record_plan keeps them as the plan's `sim_check_warnings`), or the
warning the `blis` adapter gave the value a launched run of the round set
(ask_launch keeps them as the plan's `run_warnings`). When a rung 2 plan
names a vLLM setting with no value, record_plan keeps the values one run
may try for it (`sim_candidates`, issue #209 phase 6: "what value is
best?"), picked by Ascender from the ranges BLIS tested
(ascender/sim/candidates.py); the `blis` run's go covers those values only.

**The cost record.** sync() is the run's collect step on Ascender's side:
the runtime knows no case and no plan estimate. For each finished simulator
run (completed, failed or cancelled) it adds one line to
guide/run-costs.jsonl (ascender.guide.append_run_cost: one line per case and
run, so running it twice adds nothing), with the dollars the run's collect
reported (the runtime's status `spend`), else "not known". The skill's flow
syncs right after a launch, while the run still runs, so draft_ready (the
step after the investigation collects the run) syncs first too: a finished
run gets its line before its answer is drafted (step 2 review).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import (checkouts, study_tools as tools_mod, inbox, ledger, standing_rule,
                      unattended)
from ascender.cases import ended_cards, leads as leads_mod, loop as loop_mod, store, versions
from ascender.seams import approvals as approvals_mod
from detectors.core import files, scope

#: The ten verdict levels (design, "Verdicts and actions"): where the fix
#: belongs, and who it goes to.
LEVELS = {
    "deployment-config": "operators", "infrastructure": "operators",
    "workload-policy": "operators", "docs-usability": "operators, then llm-d docs",
    "project-bug": "llm-d developers", "project-feature": "llm-d developers",
    "project-architecture": "llm-d developers, as a question",
    "project-direction": "maintainers, as a question",
    "nothing-to-do": "the ledger", "cant-tell": "the owner",
}
#: Levels that close the case right after the verdict. The rest rest at
#: Verdict until Phase 6's Action.
CLOSE_AFTER_VERDICT = ("nothing-to-do", "cant-tell")
VERDICT_FILE = "verdict.json"
VERDICT_SCHEMA = "verdict/1"
STUDIES = "studies"
WORKTREES = "worktrees"
LEDGER_HEADING = "## Case ledger"
#: The plan's log of steps. Everything above it (and the case ledger block)
#: is the plan's scope, fixed once the plan is approved (check_scope).
STEP_LOG_HEADING = "## Step log"
#: The copy of the plan as approved, beside plan.md (check_scope reads it).
APPROVED_COPY = "plan.approved.md"
#: What a plan's go fixes: kept as they were approved, checked by check_scope.
FROZEN = ("predicted_gain", "side_effects_to_watch", "rung", "methods", "loop_limits")
#: The loop limits a plan may set (`loop_limits` in the case ledger;
#: optional): the same parts as cluster.yaml's guide.loop_limits.
LOOP_LIMITS = standing_rule.LOOP_PARTS
#: The method a plan's `methods` names to cover each step of the cheap loop
#: (ascender.cases.loop, which keeps the table light for ascender move-on).
LOOP_STEP_METHODS = loop_mod.LOOP_STEP_METHODS
#: The capabilities that run the simulator: one at a time on this machine.
#: `blis`: the before/after run on a finding's pool twin (issue #209).
SIM_CAPABILITIES = ("blis",)
IN_FLIGHT = ("accepted", "running", "cancel_requested", "recovery_required")
#: Fields a verdict needs, set or with a reason.
LEDGER_FIELDS = ("goal", "predicted_gain", "side_effects_to_watch", "approvals",
                 "launches", "conditions", "evidence_links", "workaround")
REVIEWS = ("approve", "edit", "rework", "deny")


class StageError(ValueError):
    pass


def _q(ws: Path) -> store.LocalWorkQueue:
    return store.LocalWorkQueue(ws)


def _ev(kind: str, case: Mapping[str, Any], *, who: str, source: str, detail: Mapping,
        key: Any = None, at: Optional[str] = None) -> dict[str, Any]:
    return ledger.make(kind, who=who, source=source, cluster_id=case["cluster_id"],
                       pool_id=case["pool_id"], case_id=case["case_id"], detail=detail,
                       key=key, at=at)


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _stage(ws: Path, case: dict[str, Any], to: str, *, by: str, why: str,
           source: str = "agent", at: Optional[str] = None) -> Optional[dict]:
    if case["stage"] == to:
        return None
    ev = _ev("stage", case, who=by, source=source, at=at,
             key=[case["stage"], to, why, at or ledger.now_text()],
             detail={"from": case["stage"], "to": to, "why": why})
    case["stage"] = to
    return ev


def not_paused(case: Mapping[str, Any]) -> None:
    """A case paused as stale (Phase 5, ascender.changes.stale) moves on only
    after the owner's choice."""
    if case.get("waiting") != store.PAUSED_STALE:
        return
    from ascender.changes import stale as stale_mod
    st = case.get("stale") or {}
    days = ", ".join(st.get("days") or []) or "a later day"
    raise StageError(
        f"{case['case_id']} is paused: a change on {days} may have made its evidence stale. "
        f"The owner chooses first: answer inbox item {st.get('item_id')}, or in chat "
        f"`ascender case stale {case['case_id']} --choice "
        f"{'|'.join(stale_mod.choices_at(case.get('stage')))} --who <name>`")


def not_waiting_rung3(case: Mapping[str, Any]) -> None:
    """A case waiting at rung 3 (Phase 7) moves on only through its own steps:
    the owner's rung 3 go, then its results (or the owner giving up on them)."""
    if case.get("waiting") != store.WAITING[0]:
        return
    r3 = case.get("rung3") or {}
    cid = case["case_id"]
    if r3.get("approved"):
        nxt = (f"for its results from the owner's test cluster (item "
               f"{r3.get('results_item')}). Next: `ascender case rung3-import {cid} "
               "--results DIR --who <name>`, or the owner gives up on them with "
               f"`ascender case rung3-abandon {cid} --who <name>`")
    else:
        nxt = (f"for the owner's rung 3 go (item {r3.get('item_id')}). Next: the owner "
               f"answers it, or says no with `ascender case rung3-abandon {cid} --who <name>`")
    raise StageError(f"{cid} waits at rung 3, " + nxt)


def _need(case: Mapping[str, Any], *stages: str) -> None:
    if case["status"] != "open":
        raise StageError(f"finding {case['case_id']} is done ({store.ended_words(case)})")
    not_paused(case)
    not_waiting_rung3(case)
    if case["stage"] not in stages:
        raise StageError(f"{case['case_id']} is at {case['stage']}, not {' or '.join(stages)}")


def _human(source: str, who: Optional[str], what: str,
           environ: Optional[Mapping[str, str]]) -> None:
    if source not in ledger.HUMAN_SOURCES:
        raise StageError(f"{what}: source must be chat, inbox or ui")
    if source in ledger.LIVE_SOURCES:
        unattended.refuse_if_set(what, environ)
        if not str(who or "").strip():
            raise StageError(f"{what}: say who chose (--who)")


def _supersede(ws: Path, iid: str, *, by: str, result: str) -> None:
    """Mark an old go item spent, unless an answer to it was already acted on
    (a rework or a returned draft): that record stays as it is."""
    if iid not in inbox.handled(ws):
        inbox.mark_handled(ws, iid, by=by, result=result, answer_digest=None)


def _spend_card(ws: Path, iid: Optional[str], facts: Mapping[str, Any], *, what: str,
                answering: Optional[str]) -> None:
    """After the owner's go on a plan or a draft is used, mark its inbox
    card handled. A go given in chat names no item (`item_id` None), so
    without this the card stayed open: the page still offered its button,
    and a click was refused because the finding had moved on. The card the
    caller is answering (`answering`: apply.answer, the page or chat) is
    left for the caller, which records it with the answer's digest."""
    if iid and iid not in (facts.get("item_id"), answering):
        _supersede(ws, iid, by=f"ascender case ({facts.get('source')}, {facts.get('who')})",
                   result=f"{what} approved by {facts.get('who')} in {facts.get('source')} "
                          f"with code {facts.get('short_code')}")


#: The owner's own say that sends a plan or a draft back (review_plan,
#: return_draft). The standing rule never approves those bytes again.
SENT_BACK = {"plan": ("plan-reworked", "plan-denied"), "draft": ("draft-returned",)}


def _owner_said(ws: Path, case: Mapping[str, Any], kind: str, digest: str) -> Optional[str]:
    """Why the owner's own say about this plan or draft comes before the
    standing rule, or None (findings guide design, owner 2026-11-25: the rule
    approves Ascender's own plan and draft; sending one back is the owner's
    undo). They sent these very bytes back, or they answered the item that
    asks about this case's plan or draft and the answer waits to be acted on
    (`ascender inbox apply`). As for facts and sweep rules (progress note x).
    This says nothing about what qualifies; standing_rule.py does that."""
    for e in _q(ws).events(case["case_id"]):
        if e.get("kind") in SENT_BACK[kind] and e.get("source") in ledger.HUMAN_SOURCES \
                and (e.get("detail") or {}).get("sha256") == digest:
            return (f"you sent this {'plan' if kind == 'plan' else 'draft answer'} back "
                    f"({e.get('event_id')}), so the standing rule does not approve it")
    iid = (case.get(kind) or {}).get("item_id")
    if iid and inbox.status(ws, {"item_id": iid}) == "answered":
        return (f"your answer to item {iid} waits to be acted on (`ascender inbox apply`), "
                "so the choice is yours")
    return None


def _own_item(ws: Path, case: Mapping[str, Any], iid: str, what: str) -> None:
    """A go card's item is named by the file's bytes alone (groundwork G3). If
    the same bytes were already carded for another case, refuse: one go must
    never stand for two cases."""
    other = inbox.find_item(ws, iid).get("case_id")
    if other not in (None, case["case_id"]):
        raise StageError(f"this {what} is byte for byte the one finding {other} put in the "
                         f"inbox ({iid}); make it name this finding ({case['case_id']}) so "
                         "its go is its own")


#: How many "Why this asks you" records a finding keeps (case.json
#: `why_asks`, by item ID): the newest ones; an older card shows its one line.
WHY_ASKS_KEPT = 20


def keep_why(case: dict[str, Any], iid: str, grant: standing_rule.Grant) -> None:
    """Keep the standing rule's whole answer for the go card `iid` (issue
    #36), in case.json `why_asks`; the guide and the page show it on the
    card. The caller saves the case."""
    kept = dict(case.get("why_asks") or {})
    kept.pop(iid, None)
    kept[iid] = grant.explain()
    case["why_asks"] = dict(list(kept.items())[-WHY_ASKS_KEPT:])


def _git(*args: str):
    return checkouts.git(*args)


def study_path(ws: Path, case: Mapping[str, Any], study: Optional[str] = None) -> Path:
    rows = case.get("studies") or []
    if not rows:
        raise StageError(f"{case['case_id']} has no study yet; open it first")
    if study is None:
        # A rung 3 results study (Phase 7) is a follow-up of the case's study,
        # never the one a stage means by default.
        rows = [r for r in rows if r.get("role") != "sim2real"] or rows
        if len(rows) != 1:
            raise StageError(f"{case['case_id']} has {len(rows)} studies; say which (--study)")
        return Path(ws) / rows[0]["path"]
    for r in rows:
        if study in (r["slug"], r["path"], r.get("repo")):
            return Path(ws) / r["path"]
    raise StageError(f"{case['case_id']} has no study {study!r}")


# --------------------------------------------------------------------------- #
# Blind spots: a value the case needs that was not collected, or was inferred
# --------------------------------------------------------------------------- #


CANT_TELL_KEY = "cant-tell"


def _ask_cant_tell(ws: Path, case_id: str, *, reason: Optional[str],
                   missing: Optional[Sequence[str]], by: str) -> Optional[str]:
    """An unattended "can't tell" is refused, and the code asks the owner
    itself, so the question never rests on the agent remembering to
    (findings guide design, owner 2026-11-25, "Your input": "A result that
    says 'can't tell': always asked: what would answer it, and whether to
    try again"). It is a blind-spot item at the verdict: "supply" gives a
    value and Ascender tries again; "unknown" leaves the finding for a
    session with the owner, who ends it as "can't tell" or sends it back.
    Asked once: nothing is written when a question at the verdict is still
    open or was answered "unknown", or the finding is not open at its
    verdict. The item's ID, or None."""
    ws = Path(ws)
    q = _q(ws)
    try:
        case = q.get(case_id)
    except (OSError, ValueError, KeyError):
        return None
    if case.get("status") != "open" or case.get("stage") != "verdict" or case.get("waiting"):
        return None
    at_verdict = [b for b in case.get("blind_spots") or []
                  if isinstance(b, Mapping) and b.get("stage") == "verdict"]
    if any(not b.get("answered") or (b.get("answered") or {}).get("choice") == "unknown"
           for b in at_verdict):
        return None
    key = CANT_TELL_KEY if not at_verdict else f"{CANT_TELL_KEY}-{len(at_verdict) + 1}"
    what = ", ".join(str(m) for m in missing or [] if str(m).strip()) or "not named"
    why_text = " ".join(str(reason or "").split()) or "no reason given"
    path, evs = ask_try_again(
        ws, case, key=key,
        question=(f"The answer can't tell: {why_text}. What is missing: {what}. If you know "
                  "it, give it, and Ascender gives the verdict again with it. Or Ascender "
                  "tries again another way, or the finding ends here as \"can't tell\"."),
        why="a \"can't tell\" always asks you what would answer it, and whether to try "
            f"again ({standing_rule.DECIDED})", by=by)
    q.save(case)
    q.add_events(case_id, evs)
    return path.stem


def ask_value(ws: Path, case: dict[str, Any], *, key: str, question: str, why: str,
              by: str, day: Optional[str] = None,
              evidence: Optional[Mapping[str, Any]] = None, lead: Any = None,
              about_checkout: bool = False, about_twin: bool = False,
              environ: Optional[Mapping[str, str]] = None) -> tuple[Path, list[dict]]:
    """Write a blind-spot item; the owner answers `choice: supply` with
    `value: ...`, or `choice: unknown`. `evidence` is what the question
    rests on (versions.question_evidence): an "unknown" keeps it, and
    holds until it changes (versions.held_now). Returns (item, new events).

    A fact is asked only after every cheap step (ascender.cases.exits,
    fact_problems): with a leads list, every lead is closed, none the
    session may run is open, and the question names its lead (`lead`),
    one blocked because only a person knows it. Refused (StageError)
    otherwise, naming what is missing; nothing is written. A question at
    Open about the checkout (`about_checkout`: the commit, the clone) is not
    about a lead, and asks as before. Nor is a fact the pool twin needs and
    the saved config does not hold (`about_twin`: the model, the chip, the
    fabric; ascender.sim.twin)."""
    not_a_lead = about_checkout or about_twin
    gate = None if not_a_lead else _fact_gate(ws, case, lead, need_lead=True,
                                              what="asking the owner for a value",
                                              environ=environ)
    day = day or ledger.now_text()[:10]
    if evidence:
        if_unknown = ("If nobody can tell, answer `choice: unknown`: the finding is parked, "
                      "and nobody is asked this again while it rests on "
                      f"{versions.evidence_text(evidence)}. Once that changes, Ascender "
                      "looks again by itself.")
    else:
        if_unknown = ("If nobody can tell, answer `choice: unknown`; the finding may then "
                      "end as done, \"can't tell from here\", naming what is missing.")
    found = leads_mod.read(ws, case["case_id"]) if not not_a_lead else None
    path, written = inbox.write_item(
        ws, day=day, kind="blind-spot", key=[case["case_id"], key],
        title=f"A value this finding needs: {key}",
        body=_with_leads(f"{question}\n\nWhy it is asked: {why}", found,
                         steps=_steps(ws, case, found, environ), about=gate)
             + "\n\nIf you know it, answer "
             "`choice: supply` and add a line `value: <the value>`. It is kept as a dated "
             f"fact you supplied, for this finding. {if_unknown}\n\n"
             f"In chat, the command is `ascender case supply {case['case_id']} --key {key} "
             "--value <the value> --who <your name>` (or `--unknown` in place of `--value`).",
        choices=[{"choice": "supply", "means": "here is the value (add `value:`)"},
                 {"choice": "unknown", "means": "nobody can tell; record it as missing"}],
        cluster_id=case["cluster_id"], pool_id=case["pool_id"], case_id=case["case_id"],
        created_by=f"ascender case ({by})")
    iid = path.stem
    evs = []
    if not any(b.get("item_id") == iid for b in case.get("blind_spots") or []):
        # The stage it was asked at: a value asked at the verdict is a "can't
        # tell" asked of the owner (ascender/moving_on.py, findings guide
        # design, owner 2026-11-25, "Your input").
        case.setdefault("blind_spots", []).append(
            {"key": key, "item_id": iid, "asked_at": ledger.now_text(), "question": question,
             "why": why, "answered": None, "stage": case.get("stage"),
             **({"evidence": dict(evidence)} if evidence else {}),
             **({"leads_version": found.get("version")} if found else {}),
             **({"about_leads": gate} if gate else {})})
        evs.append(_ev("blind-spot", case, who=by, source="agent", key=["asked", key, iid],
                       detail={"key": key, "item_id": iid, "why": why,
                               **({"about_leads": gate} if gate else {})}))
    return path, evs


#: The "can't tell" question at the verdict (owner, 2026-12-02: a blind spot
#: asks only for a fact, so "should Ascender look again or close this?" had
#: no way to be answered). One item, three choices: the fact, try again, or
#: end. Each choice is the owner's; the new round's plan, and any capture or
#: run in it, still asks for its own go.
TRY_AGAIN_KIND = "try-again"
TRY_AGAIN_CHOICES = (
    ("supply", "I know what is missing: here it is (add `value:`); Ascender gives the "
               "verdict again with it"),
    ("try-again", "try again: Ascender sets this round aside and studies it again (say how "
                  "in `note:`, if you like); the new plan, and any capture or run in it, "
                  "asks for its own go"),
    ("end", "stop here: the finding ends as done, \"can't tell from here\""),
)


#: A try-again item with no leads list says so: the owner then starts
#: from the question alone.
NO_LEADS = ("Ascender has written no list of where to look for this finding yet, so "
            "this question rests on the answer alone.")


def _with_leads(body_top: str, found: Optional[Mapping[str, Any]],
                none: Optional[str] = None, *, steps: str = "",
                about: Optional[Sequence[int]] = None) -> str:
    """The item's top part, then the lead the question is about (`about`),
    the finding's leads list (leads.render_leads) and what each step found
    (`steps`: leads.steps_found), or `none` when it has no list."""
    section = leads_mod.render_leads(found)
    if section:
        if about:
            rows = {x.get("id"): x for x in (found or {}).get("leads") or []}
            ids = [i for i in about if i in rows]

            def names(part: Sequence[int]) -> str:
                return ", ".join(f"lead {i} ({rows[i].get('look')})" for i in part)
            person = [i for i in ids if rows[i].get("blocked") == "needs-person"]
            # Else a lead only a new round can run (ascender.cases.exits,
            # new_round): whether to try again is about it.
            later = [i for i in ids if i not in person]
            said = []
            if person:
                said.append(f"This question is about {names(person)}: only a person "
                            "knows it.")
            if later:
                it = "it" if len(later) == 1 else "them"
                said.append(f"This question is {'also ' if person else ''}about whether to "
                            f"try again for {names(later)}: the cheap loop could not run {it} "
                            "in this round (see \"Not run in this round\").")
            if said:
                body_top += "\n\n" + " ".join(said) + " Every other lead is closed."
        return "\n\n".join(x for x in (body_top, section, steps) if x)
    return f"{body_top}\n\n{none}" if none else body_top


def _steps(ws: Path, case: Mapping[str, Any], found: Optional[Mapping[str, Any]],
           environ: Optional[Mapping[str, str]] = None) -> str:
    """What each step found, for an item that shows the leads list, and
    the leads the loop did not run because it stopped at a limit."""
    if not found:
        return ""
    from ascender.cases import exits as exits_mod
    return exits_mod.ask_section(ws, case, environ)


def _fact_gate(ws: Path, case: Mapping[str, Any], lead: Any, *, need_lead: bool, what: str,
               environ: Optional[Mapping[str, str]]) -> Optional[list[int]]:
    """A fact is asked only after every cheap step (ascender.cases.exits,
    fact_problems). Refuses (StageError) naming each missing condition;
    returns the leads the question is about, or None with no leads list."""
    from ascender.cases import exits as exits_mod
    got = exits_mod.fact_problems(ws, case, lead, need_lead=need_lead, environ=environ)
    if got is None:
        if lead is not None:
            raise StageError(f"{case['case_id']} has no leads list, so the question can't be "
                             f"about lead {lead}; leave --lead out")
        return None
    problems, about = got
    if problems:
        raise StageError(exits_mod.fact_refusal(problems, what))
    return about


def ask_try_again(ws: Path, case: dict[str, Any], *, key: str, question: str, why: str,
                  by: str, day: Optional[str] = None, lead: Any = None,
                  environ: Optional[Mapping[str, str]] = None) -> tuple[Path, list[dict]]:
    """At the verdict, when the answer can't tell: ask the owner whether
    they know what is missing, whether to try again, or to end it. Kept
    with the finding's blind spots (kind try-again, stage verdict). The
    item shows the finding's leads list (ascender.cases.leads) and what each
    step found, so the owner can pin one or veto one in the note. With a
    list, it is asked only after every cheap step, about a lead only a
    person knows (`lead`, else every lead blocked so; ascender.cases.exits);
    refused (StageError) otherwise, naming what is missing. Returns (item,
    new events)."""
    cid = case["case_id"]
    if case.get("stage") != "verdict" or case.get("status") != "open":
        raise StageError(f"{cid} is at {case.get('stage')}: whether to try again is asked "
                         "only at the verdict, when the answer can't tell. For a fact the "
                         f"finding needs, use `ascender case ask-value {cid}`")
    gate = _fact_gate(ws, case, lead, need_lead=False,
                      what="asking the owner whether to try again", environ=environ)
    day = day or ledger.now_text()[:10]
    found = leads_mod.read(ws, cid)
    path, _written = inbox.write_item(
        ws, day=day, kind=TRY_AGAIN_KIND, key=[cid, key],
        title=f"The answer can't tell: try again? ({key})",
        body=_with_leads(f"{question}\n\nWhy it is asked: {why}", found, NO_LEADS,
                         steps=_steps(ws, case, found, environ), about=gate) + "\n\n"
             "Answer `choice: supply` with a line `value: <what you know>` if you know what "
             "is missing; `choice: try-again` (a `note:` may say how) to study it again; or "
             "`choice: end` to end the finding as \"can't tell from here\".\n\n"
             f"In chat: `ascender case try-again {cid} --key {key} --choice "
             "supply|try-again|end [--value V] [--note N] --who <your name>`.",
        choices=[{"choice": c, "means": m} for c, m in TRY_AGAIN_CHOICES],
        cluster_id=case["cluster_id"], pool_id=case["pool_id"], case_id=cid,
        created_by=f"ascender case ({by})")
    iid = path.stem
    evs = []
    if not any(b.get("item_id") == iid for b in case.get("blind_spots") or []):
        case.setdefault("blind_spots", []).append(
            {"key": key, "item_id": iid, "asked_at": ledger.now_text(), "question": question,
             "why": why, "answered": None, "stage": "verdict", "kind": TRY_AGAIN_KIND,
             **({"leads_version": found.get("version")} if found else {}),
             **({"about_leads": gate} if gate else {})})
        evs.append(_ev("blind-spot", case, who=by, source="agent", key=["asked", key, iid],
                       detail={"key": key, "item_id": iid, "why": why,
                               "kind": TRY_AGAIN_KIND,
                               "leads": len((found or {}).get("leads") or []),
                               **({"about_leads": gate} if gate else {})}))
    return path, evs


# --------------------------------------------------------------------------- #
# A setup fix (cheap-step rules, phase 1)
# --------------------------------------------------------------------------- #
#
# An ask is one of three kinds: a fact only a person knows (a blind spot, a
# try-again), a go for a costly step (the go cards), or a setup fix: a step
# Ascender can't do until something on the host or in its access changes (a
# metrics key missing from the session, no tool, a login). A setup fix is
# never a question: it writes one `setup` item (ascender.preflight) and the
# finding waits, held as stuck (holds.setup_hold), until the preflight says
# the ability is ready. A free read (saved snapshot data, the workspace's
# records, code at any version Ascender can fetch: `ascender case checkout`)
# is never asked at all.

WAITS_FOR_SETUP = "waits-for-setup"
#: The same kind as ascender.preflight.SETUP_WAIT_ENDED.
SETUP_WAIT_ENDED = "setup-wait-ended"


def ask_setup(ws: Path, case_id: str, *, need: str, why: str, by: str,
              token_env: Optional[str] = None, seen: Optional[str] = None,
              environ: Optional[Mapping[str, str]] = None, probe: bool = True,
              connect_: Any = None) -> dict[str, Any]:
    """The finding waits for a setup fix of `need` (one of
    preflight.ABILITIES). The preflight runs first, in this session (for
    capture, with `token_env`: the env var the study's capture uses).

    When it says the ability is ready and the step saw nothing it can't
    see, there is nothing to wait for, and this is refused. A metrics key
    that is set but refused (it ran out, or has no access) shows in the
    preflight as not ready, so it needs no `seen`. `seen` is what the step
    itself saw that the preflight still can't check (its error line: say, a
    log-read login that was refused, or a permission the preflight does not
    test), and anything at all with `probe` False (`--no-probe`: the key is
    not tried). It is recorded even when the preflight says ready, and the
    wait then needs the owner's `fixed` (preflight.lets_go).

    Else the wait is recorded (`wait_setup`: the need, the env var's NAME,
    what the step saw, and the stage it was asked at; a `waits-for-setup`
    event) and the one setup item for `need` is written, or written again
    naming this finding too. Asked again the same way: the item is brought
    up to date, and nothing else changes. May run unattended: it records a
    wait, not the owner's choice. Returns {state, case, item_id, found,
    hold}."""
    from ascender import preflight
    from ascender.cases import holds
    ws = Path(ws)
    if need not in preflight.ABILITIES:
        raise StageError(f"--need is one of {', '.join(preflight.ABILITIES)}, not {need!r}")
    why = " ".join(str(why or "").split())
    if not why:
        raise StageError("say what the step needed it for (--why)")
    if token_env and need != "capture":
        raise StageError("--token-env is for --need capture only")
    seen = preflight.seen_text(seen)
    q = _q(ws)
    case = q.get(case_id)
    if case.get("status") != "open":
        raise StageError(f"finding {case_id} is done ({store.ended_words(case)}); nothing "
                         "waits")
    try:
        var = preflight.token_env_name(token_env) if need == "capture" else None
        res = preflight.run(ws, by=f"ascender case ask-setup ({by})", environ=environ,
                            token_env=var, probe=probe, connect_=connect_)
    except preflight.PreflightError as exc:
        raise StageError(str(exc)) from None
    found = dict(res["doc"]["abilities"][need])
    if found["ready"] and not seen:
        if need != "capture":
            key = ""
        elif probe:
            key = ("A metrics key that ran out or has no access shows here as not ready, "
                   "so it needs no --seen. ")
        else:
            key = ("This ran with --no-probe, so the metrics key was not tried. If the "
                   "step's key was refused, ask again without --no-probe: the preflight "
                   "then tries the key and shows a refused key as not ready, so it needs "
                   "no --seen. If you can't probe, ask again with --seen. ")
        raise StageError(f"the preflight says {need} is ready now ({found['why']}), so there "
                         f"is no setup fix to wait for: go on with the step. {key}If the "
                         "step itself was refused in a way the preflight can't check (a "
                         "log-read login that was refused, or a permission the preflight "
                         "does not test), ask again with --seen and the step's error line. "
                         "Nothing was recorded.")
    if found["ready"]:
        found["why"] = (f"the step saw: {seen.rstrip('.')} (the preflight can't check this; "
                        f"it says: {found['why']})")
        found["fix"] = ("Fix what the step saw (for example, log in again, or give the "
                        "account the permission it lacks), in the session that runs Ascender, "
                        f"then answer this item `{preflight.FIXED}`.")
    case = q.get(case_id)
    old = preflight.wait_of(case)
    same = bool(old) and (old.get("need"), old.get("token_env"), old.get("seen")) == (
        need, var, seen)
    state = "already" if same else "waiting"
    if state == "waiting":
        case["wait_setup"] = {"need": need, "why": why, "by": str(by), "at": ledger.now_text(),
                              "item_id": None, "stage": case.get("stage"), "token_env": var,
                              "seen": seen}
        q.save(case)
    iid = preflight.write_setup_item(ws, need, why=case["wait_setup"]["why"], found=found,
                                     by=by)
    if state == "waiting":
        case["wait_setup"]["item_id"] = iid
        q.save(case)
        q.add_events(case_id, [_ev(WAITS_FOR_SETUP, case, who=str(by), source="agent",
                                   at=case["wait_setup"]["at"],
                                   key=[WAITS_FOR_SETUP, need, case["wait_setup"]["at"]],
                                   detail={"need": need, "why": why, "item_id": iid,
                                           "token_env": var, "seen": seen,
                                           "found": found["why"]})])
        # It waited for another ability before: that item is closed when no
        # finding waits for it now.
        preflight.close_unwaited(ws, by=f"ascender case ask-setup ({by})",
                                 why=f"{case_id} waits for {need} instead")
    return {"state": state, "case": case, "item_id": iid, "found": found,
            "hold": holds.setup_hold(ws, case)}


def clear_setup(ws: Path, case_id: str, *, why: str, by: str) -> dict[str, Any]:
    """End a finding's wait for a setup fix before the preflight says it is
    ready (say, the study found another way). Its setup item is closed too
    when no other finding waits for it. Refused when it waits for none."""
    from ascender import preflight
    ws = Path(ws)
    why = " ".join(str(why or "").split())
    if not why:
        raise StageError("say why the wait ends (--why)")
    q = _q(ws)
    case = q.get(case_id)
    old = case.get("wait_setup")
    if not isinstance(old, Mapping) or not old.get("need"):
        raise StageError(f"finding {case_id} waits for no setup fix; nothing to end")
    case["wait_setup"] = None
    q.save(case)
    need = str(old["need"])
    q.add_events(case_id, [_ev(SETUP_WAIT_ENDED, case, who=str(by), source="agent",
                               detail={"need": need, "item_id": old.get("item_id"),
                                       "why": why})])
    closed = preflight.close_unwaited(ws, by=f"ascender case ask-setup ({by})", why=why)
    return {"case": case, "closed": closed}


def try_again(ws: Path, case_id: str, *, key: str, choice: str, who: str, source: str,
              value: Optional[str] = None, note: Optional[str] = None,
              item_id: Optional[str] = None, tools: Optional[tools_mod.StudyTools] = None,
              environ: Optional[Mapping[str, str]] = None,
              at: Optional[str] = None) -> dict[str, Any]:
    """The owner's answer to a try-again question: supply (a dated fact, as
    for a blind spot), try-again (this round is set aside and the finding
    goes back to Open, as a reopen does), or end (closed as "can't tell").
    Returns {state, case}."""
    _human(source, who, "a choice on a \"can't tell\" answer", environ)
    names = [c for c, _m in TRY_AGAIN_CHOICES]
    if choice not in names:
        raise StageError(f"choice is one of {', '.join(names)}")
    q = _q(ws)
    case = q.get(case_id)
    if case["status"] != "open":
        raise StageError(f"finding {case_id} is done ({store.ended_words(case)})")
    b = next((x for x in case.get("blind_spots") or [] if x.get("key") == key
              and x.get("kind") == TRY_AGAIN_KIND
              and (item_id is None or x.get("item_id") == item_id)), None)
    if b is None:
        raise StageError(f"{case_id} asked no try-again question {key!r}"
                         + (f" in item {item_id}" if item_id else ""))
    if b.get("answered"):
        raise StageError(f"{case_id}'s question {key} is answered already "
                         f"({b['answered'].get('choice')})")
    not_paused(case)
    if case.get("stage") != "verdict":
        raise StageError(f"{case_id} is at {case.get('stage')}, no longer at its verdict")
    if choice == "supply":
        case = supply_value(ws, case_id, key=key, choice="supply", who=who, source=source,
                            value=value, note=note, item_id=item_id, environ=environ, at=at)
        return {"state": "supplied", "case": case}
    busy = [str(l.get("inv_id")) for l in case.get("launches") or []
            if isinstance(l, Mapping) and l.get("state") in IN_FLIGHT]
    if busy:
        raise StageError(f"{case_id} has a launch in flight ({', '.join(busy)}); choose "
                         "after it ends (`ascender case sync`)")
    at = at or ledger.now_text()
    note = " ".join(str(note or "").split()) or None
    b["answered"] = {"choice": choice, "who": who, "source": source, "at": at, "note": note}
    ev = _ev("try-again-choice", case, who=who, source=source, at=at,
             key=["try-again", key, choice, b.get("item_id")],
             detail={"key": key, "choice": choice, "item_id": b.get("item_id"), "note": note})
    if item_id is None and inbox.status(ws, {"item_id": b["item_id"]}) == "open":
        inbox.mark_handled(ws, b["item_id"], by=f"ascender case try-again ({source}, {who})",
                           result=choice, answer_digest=None, at=at)
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    if choice == "end":
        q.add_events(case_id, [ev])
        reason = (f"can't tell from here: {who} chose to end it ({key})"
                  + (f": {note}" if note else ""))
        notes = _close(ws, case, as_="cant-tell", reason=reason, who=who, source=source,
                       tools=tools, at=at)
        return {"state": "ended", "case": q.get(case_id), "checkouts": notes}
    why = f"{who} chose to try again ({key})" + (f": {note}" if note else "")
    # "pin lead N" / "veto lead N" in the note: the owner's marks on the list.
    marked, rest = leads_mod.from_note(ws, case_id, note, who=who, source=source,
                                       environ=environ, at=at)
    text, top_id = leads_mod.try_again_text(ws, case_id, rest, b.get("question"),
                                                about=b.get("about_leads"))
    case["questions"] = list(case.get("questions") or []) + [{
        "text": text, "who": who, "source": source, "at": at,
        **({"top_lead": top_id} if top_id is not None else {}),
        **({"leads_marked": marked} if marked else {})}]
    evs = [ev] + set_aside_round(ws, case, why=why, who=who, source=source, at=at,
                                 tools=tools)
    st = _stage(ws, case, "open", by=who, source=source, at=at,
                why="tried again: check out the code and plan again")
    q.save(case)
    q.add_events(case_id, evs + ([st] if st else []))
    return {"state": "trying-again", "case": case, "round": case["rounds"][-1]["round"]
            if case.get("rounds") else None}


def supply_value(ws: Path, case_id: str, *, key: str, choice: str, who: str, source: str,
                 value: Optional[str] = None, note: Optional[str] = None,
                 item_id: Optional[str] = None, environ: Optional[Mapping[str, str]] = None,
                 at: Optional[str] = None) -> dict[str, Any]:
    """The owner's answer to a blind spot: a dated fact they supplied, or
    "unknown"."""
    _human(source, who, "supplying a value", environ)
    if choice not in ("supply", "unknown"):
        raise StageError("choice is supply or unknown")
    if choice == "supply" and not str(value or "").strip():
        raise StageError("supplying a value needs the value")
    if key.startswith("commit:") and choice == "supply" \
            and not versions.COMMIT.match(str(value).strip().lower()):
        raise StageError(f"{value!r} is not a commit (7 to 40 hex digits)")
    q = _q(ws)
    case = q.get(case_id)
    at = at or ledger.now_text()
    fact = {"key": key, "value": str(value).strip().lower() if key.startswith("commit:")
            and value else (str(value).strip() if value else None),
            "choice": choice, "who": who, "source": source, "at": at, "day": at[:10],
            "item_id": item_id, "note": note, "supplied_by_owner": True}
    ev = versions.answer_evidence(ws, case, key, item_id)
    if ev:
        fact["evidence"] = ev
    if not any(all(f.get(k) == fact[k] for k in ("key", "value", "choice", "item_id"))
               for f in case.get("supplied_facts") or []):
        case.setdefault("supplied_facts", []).append(fact)
    answered_ids: set[str] = set()
    for b in case.get("blind_spots") or []:
        if (b.get("answered") or {}).get("choice") == "same-question":
            continue          # closed as another finding's question; that one is answered
        if b["key"] == key and (item_id is None or b["item_id"] == item_id):
            b["answered"] = {"choice": choice, "who": who, "source": source, "at": at}
            answered_ids.add(b["item_id"])
            # Answered in chat (no item named): its inbox item waits no more.
            # One the owner also wrote an answer file for is left for `inbox
            # apply`, which records that answer as usual (as _not_needed).
            if item_id is None and inbox.status(ws, {"item_id": b["item_id"]}) == "open":
                inbox.mark_handled(ws, b["item_id"], by=f"ascender case supply ({source}, "
                                   f"{who})", result=f"{key}: {choice}" + (
                                       f" {fact['value']}" if fact["value"] else ""),
                                   answer_digest=None, at=at)
    if case.get("waiting") == "blind-spot" and not open_blind_spots(ws, case):
        case["waiting"] = None
    held_keys = [h.get("key") for h in (case.get("parked") or {}).get("held") or []]
    more = _unpark(case, by=who, why=f"you gave {key}") \
        if choice == "supply" and key in held_keys else []
    q.save(case)
    q.add_events(case_id, more + [_ev("fact-supplied", case, who=who, source=source, at=at,
                               key=["fact", key, choice, fact["value"], item_id],
                               detail={k: fact[k] for k in ("key", "value", "choice",
                                                            "item_id", "note")})])
    # Other findings of the pool that share this question are answered too.
    _answer_shared(ws, case, answered_ids, choice=choice, who=who, source=source, at=at)
    # "pin lead N" / "veto lead N" in the note: the owner's marks on this
    # finding's leads list (the item shows the list and says so).
    _note_marks(ws, case_id, note, who=who, source=source, environ=environ)
    return case


def open_blind_spots(ws: Path, case: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [b for b in case.get("blind_spots") or [] if not b.get("answered")]


# --------------------------------------------------------------------------- #
# One commit question per pool and baseline day
# --------------------------------------------------------------------------- #
#
# Every finding of a pool with the same baseline day ran the same code, so
# "which commit of vllm did the pool run that day?" is one question, not one
# per finding (owner, 2026-12-03). The first finding to ask writes the item;
# the others share it (their blind spot names the same item and
# `shared_with`, the finding that asked). An answer to it, from any of them,
# is the answer for all; versions.commit_for finds the value through the
# other findings too.


def _first_asker(ws: Path, case: Mapping[str, Any], key: str
                 ) -> Optional[tuple[str, dict[str, Any]]]:
    """The finding of the same pool and baseline day that asked `key` first
    and still waits (its item not yet acted on): (its ID, its blind spot)."""
    best: Optional[tuple[str, dict[str, Any]]] = None
    for other in _q(ws).open_cases():
        if not versions.same_pool_and_day(case, other):
            continue
        for b in open_blind_spots(ws, other):
            if b.get("key") != key or b.get("shared_with") or b.get("kind"):
                continue
            if inbox.status(ws, {"item_id": b["item_id"]}) == "handled":
                continue
            if best is None or (str(b.get("asked_at")), b["item_id"]) < \
                    (str(best[1].get("asked_at")), best[1]["item_id"]):
                best = (other["case_id"], b)
    return best


def _share_question(ws: Path, case: dict[str, Any], *, key: str, other: str,
                    asked: Mapping[str, Any], by: str, why: str,
                    evidence: Optional[Mapping[str, Any]] = None) -> list[dict]:
    """This finding waits on the item `other` asked; no new item."""
    iid = asked["item_id"]
    if any(b.get("item_id") == iid and not b.get("answered")
           for b in case.get("blind_spots") or []):
        return []
    ev = evidence or asked.get("evidence")
    case.setdefault("blind_spots", []).append(
        {"key": key, "item_id": iid, "asked_at": ledger.now_text(),
         "question": asked.get("question"), "why": why, "answered": None,
         "stage": case.get("stage"), "shared_with": other,
         **({"evidence": dict(ev)} if ev else {})})
    return [_ev("blind-spot", case, who=by, source="agent", key=["shared", key, iid],
                detail={"key": key, "item_id": iid, "shared_with": other, "why": why})]


def ask_commit(ws: Path, case: dict[str, Any], *, key: str, question: str, why: str,
               by: str, evidence: Optional[Mapping[str, Any]] = None
               ) -> tuple[Path, list[dict]]:
    """Ask for a `commit:<repo>`, once per pool and baseline day: share the
    question another finding asked, or write the item. (item, new events)."""
    for b in open_blind_spots(ws, case):
        if b.get("key") == key and b.get("shared_with") \
                and inbox.status(ws, {"item_id": b["item_id"]}) != "handled":
            return inbox.inbox_dir(ws) / f"{b['item_id']}.md", []
    first = _first_asker(ws, case, key)
    if first is not None:
        other, asked = first
        return (inbox.inbox_dir(ws) / f"{asked['item_id']}.md",
                _share_question(ws, case, key=key, other=other, asked=asked, by=by, why=why,
                                evidence=evidence))
    return ask_value(ws, case, key=key, question=question, why=why, by=by, evidence=evidence,
                     about_checkout=True)


def _answer_shared(ws: Path, case: Mapping[str, Any], item_ids: set[str], *, choice: str,
                   who: str, source: str, at: str) -> None:
    """The owner answered a question other findings share: theirs is
    answered too, and they wait no more for it."""
    if not item_ids:
        return
    q = _q(ws)
    for other in q.open_cases():
        if other["case_id"] == case["case_id"]:
            continue
        hit = [b for b in open_blind_spots(ws, other) if b.get("item_id") in item_ids]
        if not hit:
            continue
        for b in hit:
            b["answered"] = {"choice": choice, "who": who, "source": source, "at": at,
                             "via": case["case_id"]}
        if other.get("waiting") == "blind-spot" and not open_blind_spots(ws, other):
            other["waiting"] = None
        q.save(other)
        q.add_events(other["case_id"], [
            _ev("blind-spot", other, who=who, source=source, at=at,
                key=["shared-answer", b["key"], b["item_id"], choice],
                detail={"key": b["key"], "item_id": b["item_id"], "choice": choice,
                        "via": case["case_id"]}) for b in hit])


def _fold_into_first(ws: Path, case: dict[str, Any], b: dict[str, Any], *, by: str
                     ) -> list[dict]:
    """An older finding of the same pool and baseline day asked the same
    commit question: this finding's own item is closed as the same
    question, and it waits on the first one instead. Only an item nobody
    has answered yet; never the first asker's own."""
    if b.get("shared_with") or inbox.status(ws, {"item_id": b["item_id"]}) != "open":
        return []
    first = _first_asker(ws, case, b["key"])
    if first is None:
        return []
    other, asked = first
    if (str(asked.get("asked_at")), asked["item_id"]) >= (str(b.get("asked_at")), b["item_id"]):
        return []
    result = (f"the same question as item {asked['item_id']} (finding {other}, same pool and "
              "baseline day); one answer there fills both")
    inbox.mark_handled(ws, b["item_id"], by=by, result=result, answer_digest=None)
    b["answered"] = {"choice": "same-question", "who": by, "source": "agent",
                     "at": ledger.now_text(), "result": result, "item": asked["item_id"]}
    evs = [_ev("blind-spot", case, who=by, source="agent",
               key=["same-question", b["key"], b["item_id"], asked["item_id"]],
               detail={"key": b["key"], "item_id": b["item_id"], "result": result})]
    return evs + _share_question(ws, case, key=b["key"], other=other, asked=asked, by=by,
                                 why=b.get("why") or result)


def _not_needed(ws: Path, case: dict[str, Any], key: str, *, by: str, result: str,
                choice: str = "not-needed") -> list[dict]:
    """A fetch or clone question Ascender asked earlier, and has now done
    itself: the item is marked handled (unless the owner already wrote an
    answer, which `inbox apply` then records as usual), so nobody is asked
    for what is no longer missing. With `choice` "unknown-held": the owner
    already said nobody can tell, on the same evidence (versions.held_now)."""
    evs = []
    for b in case.get("blind_spots") or []:
        if b["key"] != key or b.get("answered"):
            continue
        state = inbox.status(ws, {"item_id": b["item_id"]})
        # A shared question (another finding's item) that finding already
        # closed: this finding's blind spot closes with it.
        if not (state == "handled" and b.get("shared_with")):
            if state != "open":
                continue
            inbox.mark_handled(ws, b["item_id"], by=by, result=result, answer_digest=None)
        b["answered"] = {"choice": choice, "who": by, "source": "agent",
                         "at": ledger.now_text(), "result": result}
        evs.append(_ev("blind-spot", case, who=by, source="agent",
                       key=[choice, key, b["item_id"]],
                       detail={"key": key, "item_id": b["item_id"], "result": result}))
    return evs


def _fetch_keys(case: Mapping[str, Any], repo: str, full: str) -> list[str]:
    """The keys of the finding's `fetch:<repo>:<commit>` questions for the
    commit `full`. The key holds the commit as it was when asked (a short
    sha, say), so a commit that `full` starts with is the same commit."""
    pre = f"fetch:{repo}:"
    out = []
    for b in case.get("blind_spots") or []:
        key = str(b.get("key", ""))
        sha = key[len(pre):].lower() if key.startswith(pre) else ""
        if versions.COMMIT.match(sha) and full.lower().startswith(sha) and key not in out:
            out.append(key)
    return out


def close_settled(ws: Path, case_id: str, *, by: str) -> list[str]:
    """Mark handled the finding's open blind-spot items that wait on nobody:
    the case's blind spot is answered already (in chat, say), or it asked to
    fetch a commit the finding's checkout is at. An item the owner wrote an
    answer file for is left for `inbox apply`. Safe to run twice."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    out: list[str] = []
    for b in case.get("blind_spots") or []:
        a = b.get("answered")
        if a and inbox.status(ws, {"item_id": b["item_id"]}) == "open":
            result = (f"{b['key']}: {a.get('choice')}, answered by {a.get('who')} in "
                      f"{a.get('source')} at {a.get('at')}")
            inbox.mark_handled(ws, b["item_id"], by=by, result=result, answer_digest=None)
            out.append(f"{b['item_id']}: {result}")
    evs: list[dict] = []
    for co in case.get("checkouts") or []:
        if co.get("removed") or not co.get("commit"):
            continue
        for key in _fetch_keys(case, co["repo"], co["commit"]):
            more = _not_needed(ws, case, key, by=by,
                               result=f"the checkout {co['path']} is at {co['commit']}")
            evs += more
            out += [f"{e['detail']['item_id']}: {key} not needed ({e['detail']['result']})"
                    for e in more]
    if evs:
        if case.get("waiting") == "blind-spot" and not open_blind_spots(ws, case):
            case["waiting"] = None
        q.save(case)
        q.add_events(case_id, evs)
    return out


# --------------------------------------------------------------------------- #
# "Nobody can tell", held until the evidence changes (owner, 2026-12-04)
# --------------------------------------------------------------------------- #
#
# The questions Open asks (`commit:<repo>`, `clone:<repo>`,
# `fetch:<repo>:<commit>`) each rest on evidence (versions.question_evidence).
# The owner's "unknown" keeps it (supply_value). While the evidence is the
# same, that "unknown" holds, for every finding it fits (versions.held_now):
# Open asks nothing and parks the finding (store.PARKED). Each run, move-on
# checks a parked finding (versions.park_check); once the evidence changes,
# Open runs again: it finds the value itself, or asks once more.


def _park(ws: Path, q: store.LocalWorkQueue, case: dict[str, Any], held: list[dict],
          evs: list[dict], *, by: str) -> dict[str, Any]:
    """Nothing to ask and something held: the finding waits quietly."""
    keys = [h["key"] for h in held]
    was = case.get("parked") or {}
    case["waiting"] = store.PARKED
    case["parked"] = {"since": was.get("since") or ledger.now_text(), "held": held}
    evs.append(_ev("blind-spot", case, who=by, source="agent",
                   key=["parked", keys, [h["evidence"] for h in held]],
                   detail={"parked": keys,
                           "why": "; ".join(versions.held_text(h) for h in held)}))
    q.save(case)
    q.add_events(case["case_id"], evs)
    return {"state": "parked", "why": [versions.held_text(h) for h in held], "case": case}


def _unpark(case: dict[str, Any], *, by: str, why: str) -> list[dict]:
    """A parked finding goes on (or asks): it is parked no more."""
    if case.get("waiting") != store.PARKED and not case.get("parked"):
        return []
    keys = [h.get("key") for h in (case.get("parked") or {}).get("held") or []]
    case["parked"] = None
    if case.get("waiting") == store.PARKED:
        case["waiting"] = None
    return [_ev("blind-spot", case, who=by, source="agent", key=["unparked", keys, why],
                detail={"unparked": keys, "why": why})]


def commit_questions(case: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The finding's open `commit:<repo>` questions, asked at Open."""
    return [b for b in open_blind_spots(None, case)
            if str(b.get("key", "")).startswith("commit:") and b.get("stage") in (None, "open")]


def recheck_commits(ws: Path, case_id: str, *, by: str) -> dict[str, Any]:
    """Look again for each commit this finding asked the owner for: when
    recorded data now names it, measured (a new snapshot recorded the vLLM
    version, say), or the owner gave it for another finding of the same pool
    and baseline day, the question is marked handled as not needed, and the
    finding waits no more for it. When the owner already said nobody can
    tell, on the same evidence (versions.held_now), it is closed as not
    asked again, and the next Open parks the finding. An inferred or
    missing commit stays asked; when an older finding of the same pool and baseline day asked it too,
    this finding's item is closed as the same question and it waits on that
    one (one question per pool and day). Changes no stage; the next Open
    makes the checkout. Safe to run twice."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    out: dict[str, Any] = {"state": "nothing", "found": [], "still": [], "case": case}
    if case["status"] != "open" or case.get("stage") != "open":
        return out
    asked = commit_questions(case)
    if not asked:
        return out
    repos = {r["name"]: r for r in versions.load_repos(ws)}
    evs: list[dict] = []
    for b in asked:
        name = str(b["key"]).split(":", 1)[1]
        repo = repos.get(name)
        if repo is None or not repo["components"]:
            out["still"].append(f"{b['key']}: no repo {name} in {versions.REPOS_FILE}")
            continue
        got = versions.commit_for(ws, case, repo, repo["components"][0])
        if got["how"] not in ("measured", "supplied") or not got["commit"]:
            h = versions.held_now(ws, case, b["key"])
            if h is not None:
                more = _not_needed(ws, case, b["key"], by=by, choice="unknown-held",
                                   result=f"not asked again: {versions.held_text(h)}")
                evs += more
                if more:
                    out.setdefault("held", []).append(f"{b['key']}: {versions.held_text(h)}")
                continue
            folded = _fold_into_first(ws, case, b, by=by)
            if folded:
                evs += folded
                out.setdefault("folded", []).append(
                    f"{b['key']}: {b['item_id']} is the same question as "
                    f"{folded[-1]['detail']['item_id']}")
                continue
            out["still"].append(f"{b['key']}: {got['how']} ({got['note'] or got['source']})")
            continue
        found = _not_needed(ws, case, b["key"], by=by,
                            result=(f"Ascender found it in recorded data: {got['commit']} "
                                    if got["how"] == "measured" else
                                    f"the owner gave it: {got['commit']} ")
                                   + f"({got['source']})")
        if found:
            evs += found
            out["found"].append(f"{b['key']}: {got['commit']} ({got['source']})")
    if evs:
        if case.get("waiting") == "blind-spot" and not open_blind_spots(ws, case):
            case["waiting"] = None
        q.save(case)
        q.add_events(case_id, evs)
    out["state"] = ("found" if out["found"] else "held" if out.get("held")
                    else "folded" if out.get("folded")
                    else "still-asked" if out["still"] else "nothing")
    return dict(out, case=case)


# --------------------------------------------------------------------------- #
# Open
# --------------------------------------------------------------------------- #


def _question(case: Mapping[str, Any], ws: Optional[Path] = None) -> str:
    q = f"{case['title']} (finding {case['case_id']}, pool {case['pool_id']}"
    q += f", goal {(case.get('goal') or {}).get('goal_id')})" if \
        (case.get("goal") or {}).get("goal_id") else ")"
    for x in case.get("questions") or []:
        q += f" Asked: {x['text']}"
    # A finding studied before carries its leads list into the new study.
    said = leads_mod.summary_words(leads_mod.summary(ws, case["case_id"])) if ws else ""
    if said:
        q += (f" Its leads list carries over: {said} "
              f"(cases/{case['case_id']}/{leads_mod.LEADS_FILE}).")
    # Issue #209, phase 7: flags that say servers sit idle, or traffic grew,
    # point to a capacity lead. A lead only: it starts nothing.
    if ws is not None:
        from ascender.sim import capacity
        # Issue #404: only a role with room at its busiest time leads to
        # "one server fewer"; an idle flag with no room says why not.
        found = capacity.room_for(ws, case)
        cap = capacity.leads_words(capacity.leads_for(ws, case, found=found))
        if cap:
            q += f" {cap}"
        no_room = capacity.room_words(found)
        if no_room:
            q += f" {no_room}"
        # Issue #491: `servers: fixed` leaves out "one server fewer".
        fixed = capacity.fixed_words(ws, found)
        if fixed:
            q += f" {fixed}"
        # Issue #403: a peer-group flag points to the router and compare
        # checks, never to "one server fewer". Suggestions only.
        peers = capacity.peer_group_words(ws, case)
        if peers:
            q += f" {peers}"
        # Issue #493: a traffic change on the finding's days is a lead, by date.
        traffic = capacity.traffic_words(ws, case)
        if traffic:
            q += f" {traffic}"
    return q


def _has_commit(clone: str, commit: str) -> Optional[str]:
    """The full commit when the clone holds it, else None."""
    r = _git("-C", clone, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def open_case(ws: Path, case_id: str, *, by: str, component: Optional[str] = None,
              tools: Optional[tools_mod.StudyTools] = None) -> dict[str, Any]:
    """Open: a checkout per repo at the pool's commit, and a study in the case
    folder. Returns {state: opened|waiting|already, ...}. A reopened finding
    that still holds its old round (a change's reopen leaves it) has that
    round set aside first (finish_reopen), so the new round gets its own
    study and plan whichever step a session runs first."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    if case["status"] != "open":
        raise StageError(f"finding {case_id} is done ({store.ended_words(case)})")
    not_paused(case)
    if _holds_reopened_round(q, case):
        finish_reopen(ws, case_id, by=by, tools=tools)
        case = q.get(case_id)
    if case["stage"] != "open":
        return {"state": "already", "stage": case["stage"], "case": case}
    comps = [component] if component else versions.case_components(case)
    if not comps:
        raise StageError(f"{case_id}: no flag names a component; say which one "
                         "(--component, as repos.yaml names it)")
    tools = tools or tools_mod.StudyTools(workspace=ws)
    evs: list[dict] = []
    waits: list[str] = []
    plan: list[tuple[dict, str]] = []
    seen_repos: set[str] = set()
    held: list[dict[str, Any]] = []

    def is_held(key: str) -> bool:
        # The owner said nobody can tell, on the same evidence: not asked
        # again (an open question for it closes), and the finding parks.
        h = versions.held_now(ws, case, key)
        if h is None:
            return False
        held.append(h)
        evs.extend(_not_needed(ws, case, key, by=by, choice="unknown-held",
                               result=f"not asked again: {versions.held_text(h)}"))
        return True

    for comp in comps:
        repo = versions.repo_for(ws, comp, case.get("pool_id"))
        if repo is None:
            raise StageError(f"no repo in {versions.REPOS_FILE} holds component {comp!r}"
                             + (f" for pool {case.get('pool_id')}"
                                if any(comp in r["components"]
                                       for r in versions.load_repos(ws)) else ""))
        if repo["name"] in seen_repos:
            continue
        seen_repos.add(repo["name"])
        got = versions.commit_for(ws, case, repo, comp)
        if got["how"] in ("inferred", "missing"):
            key = f"commit:{repo['name']}"
            if is_held(key):
                continue
            text = (f"Which commit of {repo['name']} did pool {case['pool_id']} run on "
                    f"{(case.get('baseline') or {}).get('snapshot_id')} (the finding's baseline "
                    f"day)?")
            if got["commit"]:
                text += f" Recorded data suggests {got['commit']} ({got['source']}). " \
                        "If that is right, supply it."
            text += (" One answer covers every finding of this pool with this baseline day: "
                     "they ran the same code.")
            path, more = ask_commit(ws, case, key=key, question=text, why=got["note"], by=by,
                                    evidence=versions.question_evidence(ws, case, key))
            evs += more
            waits.append(f"{repo['name']}: the commit is {got['how']}; asked in {path.name}")
            continue
        # The commit is known: now a clone that holds it (a clone is made when
        # repos.yaml gives a url). Each source in turn; the one that gave the
        # commit first.
        lead = repo
        sources = versions.sources_from(ws, lead, case.get("pool_id"), comp)
        for c in got.get("cloned") or []:
            evs.append(_cloned_ev(case, c["repo"], c["have"], by=by))
        hit = _commit_from_sources(ws, case, sources, got["commit"], by=by,
                                   first=got.get("repo"))
        evs += hit["events"]
        some_clone = hit["clone"] or next((t["clone"] for t in hit["tried"] if t["clone"]),
                                          None)
        if some_clone is not None:
            evs += _not_needed(ws, case, f"clone:{lead['name']}", by=by,
                               result=f"there is a clone now: {some_clone}")
        else:
            if is_held(f"clone:{lead['name']}"):
                continue
            path, more = ask_value(
                ws, case, key=f"clone:{lead['name']}",
                question=(f"Finding {case['case_id']} needs the code of {lead['name']}, and there "
                          f"is no clone to read it from: {_tried_words(hit['tried'], 'why')}. "
                          "Ascender clones a repo "
                          f"itself when {versions.REPOS_FILE} gives its `url:`. Please add the "
                          "url, or make a clone yourself and name it as `clone:` in "
                          f"{versions.REPOS_FILE}; then answer `choice: supply` with `value: "
                          "cloned`; or `unknown` if it can't be had."),
                why="the checkout is made from a local clone", by=by, about_checkout=True,
                evidence=versions.question_evidence(ws, case, f"clone:{lead['name']}"))
            evs += more
            waits.append(f"{lead['name']}: no clone ({_tried_words(hit['tried'], 'why')}); "
                         f"asked in {path.name}")
            continue
        if hit["full"] is None:
            fetch_key = f"fetch:{lead['name']}:{got['commit']}"
            if is_held(fetch_key):
                continue
            first = next(t for t in hit["tried"] if t["clone"])
            nohost = all(t["why"] == "the code host has no such commit"
                         for t in hit["tried"] if t["clone"])
            wrong = ("If the commit itself may be wrong, supply the right one instead: "
                     f"`ascender case supply {case['case_id']} --key commit:{lead['name']} "
                     "--value <commit> --who <your name>`." if nohost else "")
            if len(hit["tried"]) == 1:
                said = (f"The local clone {first['clone']} does not hold commit "
                        f"{got['commit']} of {lead['name']} ({got['how']}: {got['source']}). "
                        "Ascender tried to fetch it from the clone's origin "
                        f"({first['origin'] or 'none'}) and could not: {first['why']}.")
            else:
                said = (f"No source of {lead['name']} holds commit {got['commit']} "
                        f"({got['how']}: {got['source']}). Ascender tried each in turn "
                        f"({versions.sources_text(sources)}): "
                        f"{_tried_words(hit['tried'], 'fetch')}.")
            path, more = ask_value(
                ws, case, key=fetch_key,
                question=(f"{said} Please fetch it yourself (for example "
                          f"`git -C {first['clone']} fetch origin {got['commit']}`), then "
                          "answer `choice: supply` with `value: fetched`; or `unknown` if it "
                          f"can't be had. {wrong}").rstrip(),
                why="the checkout must be at the commit the pool runs", by=by,
                about_checkout=True,
                evidence=versions.question_evidence(ws, case, fetch_key))
            evs += more
            waits.append(f"{lead['name']}: commit {got['commit']} is not in "
                         + ("the clone" if len(hit["tried"]) == 1 else "any source's clone")
                         + f" and the fetch failed ({_tried_words(hit['tried'], 'why')}); "
                         f"asked in {path.name}")
            continue
        full = hit["full"]
        for key in _fetch_keys(case, lead["name"], full):
            evs += _not_needed(ws, case, key, by=by,
                               result=("Ascender fetched the commit itself" if hit["fetched"]
                                       else "the clone holds the commit now"))
        repo = dict(hit["repo"], clone=hit["clone"])
        source = got["source"]
        if len(sources) > 1 and got.get("repo") != repo["name"]:
            source += f"; checked out from {repo['name']}"
        plan.append((dict(repo, commit=full, how=got["how"], source=source), comp))
    if waits:
        evs += _unpark(case, by=by, why="Open asks again: the evidence changed")
        case["waiting"] = "blind-spot"
        q.save(case)
        q.add_events(case_id, evs)
        return {"state": "waiting", "why": waits, "case": case}
    if held:
        return _park(ws, q, case, held, evs, by=by)
    many = len(plan) > 1
    for repo, comp in plan:
        wt = ws / WORKTREES / case_id / repo["name"]
        _add_worktree(repo["clone"], wt, repo["commit"])
        rel_wt = str(wt.relative_to(ws))
        # A removed checkout made again (a reopened finding) is a new row.
        if not any(c["path"] == rel_wt and not c.get("removed")
                   for c in case.get("checkouts") or []):
            case["checkouts"].append({"repo": repo["name"], "component": comp, "path": rel_wt,
                                      "clone": repo["clone"], "commit": repo["commit"],
                                      "commit_how": repo["how"],
                                      "commit_source": repo["source"],
                                      "created_at": ledger.now_text(), "removed": None})
            evs.append(_ev("checkout", case, who=by, source="agent",
                           key=["created", rel_wt, repo["commit"]],
                           detail={"action": "created", "repo": repo["name"], "path": rel_wt,
                                   "commit": repo["commit"], "how": repo["how"],
                                   "source": repo["source"]}))
        slug = f"{case_id}-{repo['name']}" if many else case_id
        slug = re.sub(r"[^a-z0-9._-]", "-", slug.lower())
        loc = store.case_dir(ws, case_id) / STUDIES
        # A study set aside at a reopen has ended: the new round's study is a
        # follow-up of it (<slug>-round-N, its parent named).
        aside = {s["path"] for r in case.get("rounds") or [] for s in r.get("studies") or []}
        name, parent, n = slug, None, 1
        while str((loc / name).relative_to(ws)) in aside:
            parent, n = loc / name, n + 1
            name = f"{slug}-round-{n}"
        slug = name
        study = tools.new_study(slug=slug, location=loc, target=wt, question=_question(case, ws),
                                **({"parent": parent} if parent else {}))
        rel = str(study.relative_to(ws))
        if not any(s["path"] == rel for s in case.get("studies") or []):
            case["studies"].append({"slug": slug, "path": rel, "repo": repo["name"],
                                    "checkout": rel_wt, "created_at": ledger.now_text()})
            evs.append(_ev("study", case, who=by, source="agent", key=["created", rel],
                           detail={"action": "created", "path": rel, "repo": repo["name"],
                                   "checkout": rel_wt}))
    evs += _unpark(case, by=by, why="the evidence changed, and Ascender found what it needed")
    case["waiting"] = None
    ev = _stage(ws, case, "plan", by=by, why="checkout and study made")
    q.save(case)
    q.add_events(case_id, evs + ([ev] if ev else []))
    return {"state": "opened", "case": case}


# The checkout steps Open and `ascender case checkout` share.


def _cloned_ev(case: Mapping[str, Any], row: Mapping[str, Any], have: Mapping[str, Any], *,
               by: str) -> dict[str, Any]:
    """The `cloned` event for a clone made from repos.yaml's url."""
    return _ev("cloned", case, who=by, source="agent", key=["cloned", row["name"], have["clone"]],
               detail={"repo": row["name"], "url": row.get("url"), "clone": have["clone"],
                       "note": have["note"]})


def _need_origin(clone: str) -> None:
    if _git("-C", clone, "remote", "get-url", "origin").returncode != 0:
        raise StageError(f"the clone {clone} has no `origin` remote; the study needs one "
                         "(set-up rule)")


def _get_commit(case: Mapping[str, Any], repo: str, clone: str, commit: str, *,
                by: str) -> tuple[Optional[str], dict[str, Any], list[dict[str, Any]]]:
    """The full sha of `commit` in the clone; one the clone lacks is fetched
    by its sha from the clone's origin (ascender.checkouts.fetch_commit),
    with a `fetched` event. (full or None, the fetch's result or {} when no
    fetch was needed, events)."""
    full = _has_commit(clone, commit)
    if full is not None:
        return full, {}, []
    fetched = checkouts.fetch_commit(clone, commit)
    full = fetched["full"]
    if full is None:
        return None, fetched, []
    return full, fetched, [_ev("fetched", case, who=by, source="agent",
                               key=["fetched", repo, full],
                               detail={"repo": repo, "clone": clone, "commit": full,
                                       "asked_for": commit, "origin": fetched["origin"]})]


def _commit_from_sources(ws: Path, case: Mapping[str, Any], sources: list[dict[str, Any]],
                         commit: str, *, by: str, first: Optional[str] = None
                         ) -> dict[str, Any]:
    """A clone that holds `commit`: each source in turn (the one named
    `first`, if any, before the rest, as it gave the commit), its clone made
    when repos.yaml gives a url, the commit fetched from its origin when its
    clone lacks it. Stops at the first that has it; the sources after it are
    not asked. {full, repo, clone, fetched, tried: [{repo, clone, origin,
    why}], events}: `full` is None when none had it, and `tried` says what
    each source said."""
    order = sorted(sources, key=lambda r: r["name"] != first) if first else list(sources)
    out: dict[str, Any] = {"full": None, "repo": None, "clone": None, "fetched": False,
                           "tried": [], "events": []}
    for src in order:
        have = versions.ensure_clone(ws, src)
        if have["clone"] is None:
            out["tried"].append({"repo": src["name"], "clone": None, "origin": None,
                                 "why": have["why"]})
            continue
        if have["made"]:
            out["events"].append(_cloned_ev(case, src, have, by=by))
        clone = have["clone"]
        if len(order) == 1:
            _need_origin(clone)
        elif _git("-C", clone, "remote", "get-url", "origin").returncode != 0:
            out["tried"].append({"repo": src["name"], "clone": clone, "origin": None,
                                 "why": f"the clone {clone} has no `origin` remote; the "
                                        "study needs one (set-up rule)"})
            continue
        full, fetched, more = _get_commit(case, src["name"], clone, commit, by=by)
        out["events"] += more
        if full is not None:
            return dict(out, full=full, repo=src, clone=clone, fetched=bool(fetched))
        out["tried"].append({"repo": src["name"], "clone": clone,
                             "origin": fetched.get("origin"), "why": fetched.get("why")})
    return out


def _tried_words(tried: list[Mapping[str, Any]], how: str) -> str:
    """What each source said, in words; just the reason when there was one.
    `how` "fetch" names each clone and its origin too."""
    if len(tried) == 1:
        return str(tried[0]["why"])
    out = []
    for t in tried:
        if how == "fetch" and t["clone"]:
            out.append(f"{t['repo']} (clone {t['clone']}, origin {t['origin'] or 'none'}): "
                       f"{t['why']}")
        else:
            out.append(f"{t['repo']}: {t['why']}")
    return "; ".join(out)


def _add_worktree(clone: str, wt: Path, full: str) -> bool:
    """A detached worktree of the clone at `full`, at `wt`. True when made
    now; False when it is there already. Refused when `wt` is at another
    commit (this step did not make it)."""
    if wt.exists():
        head = _git("-C", str(wt), "rev-parse", "HEAD").stdout.strip()
        if head != full:
            raise StageError(f"{wt} exists at {head}, not {full}; it was not made by this step")
        return False
    wt.parent.mkdir(parents=True, exist_ok=True)
    r = _git("-C", clone, "worktree", "add", "--detach", str(wt), full)
    if r.returncode != 0:
        raise StageError(f"git worktree add failed: {r.stderr.strip()}")
    return True


EXTRA_CHECKOUT = "extra-checkout"


def checkout_version(ws: Path, case_id: str, *, repo: str, commit: str, by: str,
                     why: Optional[str] = None) -> dict[str, Any]:
    """A second checkout of one repo for the same finding, at another
    commit (say, the router version another day ran): a free read, so it is
    never asked of the owner. The same rules as Open: the repo comes from
    repos.yaml, its clone is made when repos.yaml gives a url, a commit the
    clone lacks is fetched by its sha from the clone's `origin` (objects
    only: no branch moves, no setting changes; ascender.checkouts), and the
    checkout is a detached worktree in `worktrees/<finding>/`. When
    repos.yaml lists more sources after `repo` for the same component (and
    the finding's pool), each is tried in turn, and the checkout is made
    from the first that has the commit (its name in the row). Kept in
    `extra_checkouts` (the finding's own checkouts stay as Open made them),
    removed with them when the finding is done. May run unattended. Refused
    when the finding is done or paused, still at Open (Open makes its own
    checkout first), or the commit can't be had (and says why). Returns
    {state: made|already|same, path, commit, case}."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    if case["status"] != "open":
        raise StageError(f"finding {case_id} is done ({store.ended_words(case)})")
    not_paused(case)
    if case["stage"] == "open":
        raise StageError(f"{case_id} is at Open: Open makes the finding's own checkout first "
                         f"(`ascender case open {case_id}`)")
    commit = str(commit or "").strip().lower()
    if not versions.COMMIT.match(commit):
        raise StageError(f"{commit!r} is not a commit (7 to 40 hex digits)")
    try:
        row = next((r for r in versions.load_repos(ws) if r["name"] == repo), None)
    except versions.VersionError as exc:
        raise StageError(str(exc)) from None
    if row is None:
        raise StageError(f"no repo {repo!r} in {versions.REPOS_FILE}")
    sources = versions.sources_from(ws, row, case.get("pool_id"))
    hit = _commit_from_sources(ws, case, sources, commit, by=by)
    evs: list[dict] = list(hit["events"])
    full = hit["full"]
    if full is None:
        q.add_events(case_id, evs)
        if len(sources) > 1:
            raise StageError(f"commit {commit} of {repo} is in no source's clone, and Ascender "
                             f"could not fetch it ({versions.sources_text(sources)}): "
                             + _tried_words(hit["tried"], "fetch"))
        (t,) = hit["tried"]
        if t["clone"] is None:
            raise StageError(f"no clone of {repo} to read from: {t['why']}")
        raise StageError(f"commit {commit} of {repo} is not in the clone {t['clone']}, and "
                         f"Ascender could not fetch it from its origin "
                         f"({t['origin'] or 'none'}): {t['why']}")
    clone = hit["clone"]
    names = {repo, hit["repo"]["name"]}
    own = next((c for c in case.get("checkouts") or [] if c.get("repo") in names
                and c.get("commit") == full and not c.get("removed")), None)
    if own is not None:
        q.add_events(case_id, evs)
        return {"state": "same", "path": own["path"], "commit": full, "case": case}
    repo = hit["repo"]["name"]
    wt = ws / WORKTREES / case_id / f"{repo}-at-{full[:12]}"
    rel = str(wt.relative_to(ws))
    state = "made" if _add_worktree(clone, wt, full) else "already"
    why = " ".join(str(why or "").split()) or None
    if not any(c["path"] == rel and not c.get("removed")
               for c in case.get("extra_checkouts") or []):
        case.setdefault("extra_checkouts", []).append(
            {"repo": repo, "path": rel, "clone": clone, "commit": full, "why": why,
             "created_at": ledger.now_text(), "by": str(by), "removed": None})
        evs.append(_ev(EXTRA_CHECKOUT, case, who=by, source="agent", key=["created", rel],
                       detail={"action": "created", "repo": repo, "path": rel,
                               "commit": full, "why": why}))
        q.save(case)
    q.add_events(case_id, evs)
    return {"state": state, "path": rel, "commit": full, "case": case}


# --------------------------------------------------------------------------- #
# Plan and plan review
# --------------------------------------------------------------------------- #


def read_ledger_block(plan_md: Path) -> dict[str, Any]:
    return _ledger_from_text(Path(plan_md).read_text(encoding="utf-8"), plan_md)


def _ledger_from_text(text: str, where: Any) -> dict[str, Any]:
    # The heading starts a line (heading_at), so step-log text that holds the
    # words is never read as the ledger.
    i = heading_at(text, LEDGER_HEADING)
    if i is None:
        raise StageError(f"{where} has no `{LEDGER_HEADING}` section")
    m = re.search(r"```ya?ml\n(.*?)\n```", text[i:], re.S)
    if not m:
        raise StageError(f"{where}: `{LEDGER_HEADING}` has no ```yaml block")
    try:
        doc = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as exc:
        raise StageError(f"{where}: the `{LEDGER_HEADING}` block is not valid YAML: "
                         f"{' '.join(str(exc).split())}") from None
    if not isinstance(doc, Mapping):
        raise StageError(f"{where}: the `{LEDGER_HEADING}` block is not a mapping")
    return dict(doc)


def _check_scope_fields(doc: Mapping[str, Any]) -> list[str]:
    """The optional `methods` and `loop_limits` fields: what the plan's go
    covers (the cheap loop). `methods` names the plan template's methods
    (doctor.METHODS), and `saved-data` for reading Ascender's saved days
    (LOOP_STEP_METHODS). Missing is fine: then the go does not cover the
    cheap loop, and a rung 1 study is done as before (ascender.cases.loop)."""
    from ascender.investigation.doctor import METHODS   # the names the template lists
    names = tuple(dict.fromkeys(METHODS + tuple(LOOP_STEP_METHODS.values())))
    errs = []
    if "methods" in doc:
        m = doc["methods"]
        if not (isinstance(m, list) and m and all(isinstance(x, str) and x.strip()
                                                  for x in m)):
            errs.append("methods: a list of the methods the plan may use")
        else:
            bad = [x for x in m if x not in names]
            if bad:
                errs.append(f"methods: {', '.join(map(repr, bad))} is not a method; use "
                            f"{', '.join(names)}")
    if "loop_limits" in doc:
        lim = doc["loop_limits"]
        if not isinstance(lim, Mapping):
            errs.append(f"loop_limits: a mapping with {' and/or '.join(LOOP_LIMITS)}")
        else:
            for k, v in lim.items():
                if k not in LOOP_LIMITS:
                    errs.append(f"loop_limits: {k!r} is not one of {', '.join(LOOP_LIMITS)}")
                elif isinstance(v, bool) or not isinstance(v, int) or v < 0:
                    errs.append(f"loop_limits: {k} is a whole number, 0 or more")
    return errs


def check_plan_fields(doc: Mapping[str, Any], tools: Optional[tools_mod.StudyTools] = None,
                      *, twin: Optional[Path] = None,
                      warnings: Optional[list[str]] = None,
                      candidates: Optional[dict[str, Any]] = None,
                      twin_cmd: Optional[str] = None) -> list[str]:
    """The plan's ledger fields, checked. A rung 2 plan's settings are asked
    of sim_check again, with the study's pool twin (`twin`) when one was
    built, so a router setting gets BLIS's own answer. Each warning sim_check
    gives on a yes (say, a value outside the ones BLIS was tested on) is
    added to `warnings`, when given: record_plan keeps them, and draft_ready
    refuses a draft that does not carry them (issue #209). For a vLLM
    setting the plan names with no value, the values a sweep may try,
    picked from the ranges BLIS tested (ascender/sim/candidates.py), go in
    `candidates` by setting, when given: record_plan keeps them as the
    plan's `sim_candidates` (issue #209, phase 6). A router setting with no
    twin given is refused with `twin_cmd`, the command that builds it, when
    given."""
    errs = []
    rung = doc.get("rung")
    if rung not in (1, 2, 3):
        errs.append("rung: 1, 2 or 3")
    for k in ("rung_why", "predicted_gain", "cost_estimate"):
        if not str(doc.get(k) or "").strip():
            errs.append(f"{k}: say it, or \"none: <why>\"")
    se = doc.get("side_effects_to_watch")
    if not (isinstance(se, list) and se) and not str(se or "").startswith("none:"):
        errs.append("side_effects_to_watch: a list, or \"none: <why>\"")
    errs += _check_scope_fields(doc)
    if rung == 2:
        sc = doc.get("sim_check")
        if not isinstance(sc, list) or not sc:
            errs.append("rung 2: sim_check must list each setting and the simulator check's "
                        "answer (ask it before picking rung 2)")
        else:
            for x in sc:
                s, a = str((x or {}).get("setting") or ""), str((x or {}).get("answer") or "")
                if a != "yes":
                    errs.append(f"rung 2: the simulator can't model {s!r} ({a or 'no answer'});"
                                " drop to rung 1 and say so, or wait for the owner")
                elif tools is not None:
                    v = (x or {}).get("value")
                    try:
                        got = tools.sim_check(s, value=None if v is None else str(v),
                                              **({"twin": twin} if twin is not None else {}))
                    except (tools_mod.ToolError, tools_mod.Refused) as exc:
                        errs.append(f"rung 2: sim_check could not answer for {s!r}: {exc}")
                        continue
                    if got.get("answer") != "yes":
                        build = ""
                        if got.get("kind") == "router" and twin is None and twin_cmd:
                            build = (f": it is a router setting, and sim_check answers for "
                                     f"it only from the pool twin of the finding's problem "
                                     f"day, which is not built; build it first (`{twin_cmd}`; "
                                     "`ascender move-on` names that step), then record the "
                                     "plan again")
                        errs.append(f"rung 2: sim_check says {got.get('answer')!r} for "
                                    f"{s!r}, not yes{build}")
                    else:
                        if warnings is not None:
                            for w in got.get("warnings") or []:
                                if str(w).strip() and str(w) not in warnings:
                                    warnings.append(str(w))
                        if candidates is not None and v is None:
                            from ascender.sim import candidates as cand_mod
                            got_c = cand_mod.from_answer(got)
                            if got_c is not None:
                                candidates[s] = got_c
    from ascender.cases import followup
    errs += followup.check_fields(doc.get("gain_check"))
    if rung == 3:
        from ascender.cases import rung3
        errs += rung3.check_case_fields(doc.get("rung3_case"))
    return errs


def shared_nodes(ws: Path, snapshot_id: Optional[str], pool_id: str) -> dict[str, Any]:
    """Other declared pools whose servers ran on the same nodes as this
    pool's, on the snapshot day. A pool whose namespace was not collected is
    "not known", never "shares nothing"."""
    ws = Path(ws)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    folder = ws / "snapshots" / str(snapshot_id) / "cluster-config"

    def nodes(pool: scope.Pool) -> Optional[set[str]]:
        p = folder / pool.namespace / "pods.json"
        if not p.is_file():
            return None
        out = set()
        for pod in (json.loads(p.read_text(encoding="utf-8")).get("items") or []):
            labels = {re.sub(r"[^A-Za-z0-9_]", "_", k): v
                      for k, v in ((pod.get("metadata") or {}).get("labels") or {}).items()}
            if pool.server_label is not None and \
                    labels.get(pool.server_label.name) != pool.server_label.value:
                continue
            n = (pod.get("spec") or {}).get("nodeName")
            if n:
                out.add(n)
        return out

    me = nodes(cluster.pool(pool_id))
    if me is None:
        return {"shares": [], "not_known": [{"pool_id": pool_id, "why": "its own pods were "
                                             "not collected that day"}]}
    shares, unknown = [], []
    for other in cluster.pools:
        if other.id == pool_id:
            continue
        theirs = nodes(other)
        if theirs is None:
            unknown.append({"pool_id": other.id, "why": f"namespace {other.namespace} was not "
                            f"collected on {snapshot_id}"})
        elif me & theirs:
            shares.append({"pool_id": other.id, "nodes": sorted(me & theirs)})
    return {"shares": shares, "not_known": unknown}


def record_plan(ws: Path, case_id: str, *, by: str, tools: Optional[tools_mod.StudyTools] = None,
                study: Optional[str] = None,
                appr: Optional[approvals_mod.LocalApprovals] = None) -> dict[str, Any]:
    """Read the plan the investigation skill wrote, record its ledger fields,
    and put its go card in the inbox. May run unattended."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    _need(case, "plan", "plan-review")
    if _holds_reopened_round(q, case):
        raise StageError(f"{case_id} was reopened and still holds its old round (its plan is "
                         "still approved); set it aside first: `ascender case open "
                         f"{case_id}` (or `ascender case finish-reopen {case_id}`) makes the "
                         "new round's study, then write its plan there")
    if (case.get("plan") or {}).get("approved"):
        raise StageError(f"{case_id}'s plan is approved and frozen")
    tools = tools or tools_mod.StudyTools(workspace=ws)
    appr = appr or approvals_mod.local(ws, tools)
    sp = study_path(ws, case, study)
    plan_md = sp / "plan.md"
    doc = read_ledger_block(plan_md)
    from ascender.sim import twin as twin_mod
    sim_warnings: list[str] = []
    sim_candidates: dict[str, Any] = {}
    # The twin of the finding's problem day only (plan decision 3): one built
    # for another day, before a re-baseline, says nothing about this one.
    day = (case.get("baseline") or {}).get("snapshot_id")
    twin = twin_mod.of_day(sp, day)
    errs = check_plan_fields(doc, tools, twin=twin, warnings=sim_warnings,
                             candidates=sim_candidates,
                             twin_cmd=(f"ascender sim twin --case {case_id} --day {day}"
                                       if day else None))
    from ascender.cases import exits as exits_mod
    errs += exits_mod.plan_problems(case, doc)    # a round started by an escalation
    if errs:
        raise StageError(f"{plan_md}: " + "; ".join(errs))
    if case_id not in plan_md.read_text(encoding="utf-8"):
        raise StageError(f"{plan_md} does not name its finding ({case_id}); a plan names its "
                         "finding, so its go can never be taken for another finding's")
    body = plan_md.read_bytes()          # read once: these bytes are the ones approved
    digest = hashlib.sha256(body).hexdigest()
    old = case.get("plan") or {}
    dropped = [h for h in old.get("history") or []
               if h.get("dropped") and h.get("sha256") == digest]
    if dropped and dropped[0].get("round"):
        raise StageError(f"{plan_md} is the plan set aside when the finding was reopened "
                         f"({dropped[0]['dropped']}); draft it again")
    if dropped and "for_goal" in dropped[0]:
        raise StageError(f"{plan_md} is the plan drafted for goal "
                         f"{dropped[0]['for_goal'] or 'none'}; the finding's main goal is now "
                         f"{(case.get('goal') or {}).get('goal_id') or 'none'}, so draft it "
                         "again")
    if dropped:
        raise StageError(f"{plan_md} is the plan made on the old evidence "
                         f"({dropped[0]['dropped']}); draft it again from the new baseline "
                         "snapshot")
    rule = standing_rule.check_plan(ws)
    owner_only = exits_mod.owner_only(case, doc)
    if owner_only and rule.ok:
        # A Spotlights round: never approved under the rule (owner's D4).
        rule = standing_rule.Grant(False, standing_rule.PLAN, owner_only)
    said = _owner_said(ws, case, "plan", digest) if rule.ok else None
    if old.get("sha256") == digest and case["stage"] == "plan-review":
        if said:
            return {"state": "already", "item_id": old.get("item_id"), "case": case,
                    "why": [f"asks you: {said}"]}
        if not rule.ok:
            return {"state": "already", "item_id": old.get("item_id"), "case": case}
        # Carded before the rule was on: the rule approves it now.
        stale = _goal_moved(ws, q, case, by=f"ascender case plan ({by})")
        if stale:
            raise StageError(f"{case_id}'s plan can't be approved: {stale}")
        try:
            used = appr.use_rule_go(case, sp, "plan", plan_md,
                                    for_what=f"plan approval of {case_id}")
        except approvals_mod.ApprovalError as exc:
            return {"state": "already", "item_id": old.get("item_id"), "case": case,
                    "why": [f"asks you: {exc}"]}
        case = q.get(case_id)
        evs = []
        if old.get("item_id"):
            _supersede(ws, old["item_id"], by=f"ascender case plan ({by})",
                       result=RULE_SUPERSEDED)
        return _plan_approved_under_rule(ws, q, case, sp, used, evs, by=by, tools=tools,
                                         body=body)
    shared = shared_nodes(ws, (case.get("baseline") or {}).get("snapshot_id"),
                          case["pool_id"])
    used = None
    asks: list[str] = []
    if said:
        asks.append(f"asks you: {said}")         # the owner's say first: as before
    elif rule.ok:
        try:
            used = appr.use_rule_go(case, sp, "plan", plan_md,
                                    for_what=f"plan approval of {case_id}")
        except approvals_mod.ApprovalError as exc:
            asks.append(f"asks you: {exc}")      # not approved under the rule: as before
        else:
            case = q.get(case_id)
    if owner_only:
        asks.append(f"asks you: {owner_only}")
    if used is None:
        card = appr.ask_go(case, sp, "plan", plan_md)
        iid = Path(card["item_path"]).stem
        _own_item(ws, case, iid, "plan")
        if not said and not rule.ok:
            keep_why(case, iid, rule)
        if old.get("item_id") and old["item_id"] != iid:
            _supersede(ws, old["item_id"], by=f"ascender case plan ({by})",
                       result=f"superseded: the plan changed (now {iid})")
    else:
        card, iid = {}, None
        if old.get("item_id"):
            _supersede(ws, old["item_id"], by=f"ascender case plan ({by})",
                       result=RULE_SUPERSEDED)
    side = doc.get("side_effects_to_watch")
    side = list(side) if isinstance(side, list) else [str(side)]
    for s in shared["shares"]:
        line = f"pool {s['pool_id']}, which shares {len(s['nodes'])} node(s) with this pool"
        if line not in side:
            side.append(line)
    case["plan"] = {"study": str(sp.relative_to(ws)), "file": str(plan_md.relative_to(ws)),
                    "sha256": digest, "fields": doc, "shared": shared,
                    "drafted_at": ledger.now_text(), "drafted_by": by, "item_id": iid,
                    "short_code": card.get("short_code"), "approved": None,
                    # The main goal it was drafted for (ascender.cases.main_goal):
                    # a plan for another goal is not approved.
                    "goal_id": (case.get("goal") or {}).get("goal_id"),
                    **({"sim_check_warnings": sim_warnings} if sim_warnings else {}),
                    **({"sim_candidates": sim_candidates} if sim_candidates else {}),
                    "history": list(old.get("history") or [])
                    + ([{"sha256": old["sha256"], "item_id": old.get("item_id")}]
                       if old.get("sha256") else [])}
    case["rung"] = doc["rung"]
    case["predicted_gain"] = doc["predicted_gain"]
    case["side_effects_to_watch"] = side
    evs = [_ev("plan-drafted", case, who=by, source="agent", key=["plan", digest],
               detail={"sha256": digest, "rung": doc["rung"], "item_id": iid,
                       "short_code": card.get("short_code"),
                       **({"under_standing_rule": True} if used is not None else {})})]
    if used is not None:
        return _plan_approved_under_rule(ws, q, case, sp, used, evs, by=by, tools=tools,
                                         body=body)
    ev = _stage(ws, case, "plan-review", by=by, why="plan drafted; its go is in the inbox")
    q.save(case)
    q.add_events(case_id, evs + ([ev] if ev else []))
    return {"state": "drafted", "item_id": iid, "case": case, "why": asks}


RULE_SUPERSEDED = "superseded: approved under the standing rule"


def _rule_rec(kind: str, used: Mapping[str, Any], at: str) -> dict[str, Any]:
    """The case's record of an approval under the standing rule: who
    `ascender`, source `standing-rule`, and the event that turned it on."""
    d = used["detail"]
    return {"kind": kind, "who": standing_rule.WHO, "at": at, "source": standing_rule.SOURCE,
            "rule_event": d["rule_event"], "rule_by": d["rule_by"],
            "rule_on_at": d["rule_on_at"], "why": d["why"],
            "subject_digest": d["subject_digest"], "go_id": d["go_id"]}


def _rule_detail(rec: Mapping[str, Any]) -> dict[str, Any]:
    return {k: rec[k] for k in ("rule_event", "rule_by", "rule_on_at", "why", "go_id")}


# --------------------------------------------------------------------------- #
# The plan's scope: fixed once it is approved
# --------------------------------------------------------------------------- #


def _keep_approved_copy(ws: Path, plan: Mapping[str, Any], body: bytes) -> str:
    """Copy the plan, as approved, to plan.approved.md beside it (the go
    records only its hash). `body` is the plan's bytes, read once before the
    go was used, so nothing after the go can refuse; they are the bytes
    approved. Returns the copy's path in the workspace."""
    plan_md = Path(ws) / plan["file"]
    if hashlib.sha256(body).hexdigest() != plan["sha256"]:
        raise StageError(f"{plan_md} is not the plan whose go was given; record it again "
                         "(`ascender case plan`)")
    copy = plan_md.with_name(APPROVED_COPY)
    files.atomic_write_bytes(copy, body)
    return str(copy.relative_to(ws))


def set_copy_aside(ws: Path, approved: Any, base: str) -> Any:
    """An approved plan dropped while its study is used again (sent back at
    the run's go, or re-baselined): its plan.approved.md moves to `base`.md
    (or `base`-2.md, and so on, if that is taken), so the next go never
    writes over it. Returns `approved` with `copy` naming where it went
    (unchanged when it has no copy)."""
    if not isinstance(approved, Mapping) or not approved.get("copy"):
        return approved
    ws = Path(ws)
    src = ws / approved["copy"]
    if src.name != APPROVED_COPY or not src.is_file():
        return approved
    dst = free_copy_name(src, base)
    src.replace(dst)
    return dict(approved, copy=str(dst.relative_to(ws)))


def free_copy_name(src: Path, base: str) -> Path:
    """Where an approved plan's copy beside `src` is kept aside: `base`.md,
    or `base`-2.md, and so on, when that is taken. A file already there is
    never written over, and nothing is refused for it."""
    dst, k = src.with_name(f"{base}.md"), 2
    while dst.exists():
        dst, k = src.with_name(f"{base}-{k}.md"), k + 1
    return dst


def heading_at(text: str, heading: str) -> Optional[int]:
    """Where `heading` starts a line in `text`, or None. The heading may go
    on after a space (`## Step log (newest last)`), not after a letter."""
    m = re.search(rf"^{re.escape(heading)}(?:[ \t].*)?$", text, re.M)
    return m.start() if m else None


def _scope_sections(text: str) -> dict[tuple[str, int], str]:
    """The scope part of a plan's text, by `## ` section: everything above
    `## Step log`, and the case ledger section wherever it is, less its yaml
    block (that block is compared field by field, on its own). When the
    ledger comes after `## Step log` (a plan that ends with its ledger), its
    scope ends with its yaml block: step-log entries added after it, at the
    end of the file, are step log. Keyed by (title, which one of that title:
    1, 2, ...); the text before the first section is ("", 1). Line ends are
    trimmed, so spaces there are no change."""
    led = ""
    i = heading_at(text, LEDGER_HEADING)
    if i is not None:
        m = re.compile(r"^## ", re.M).search(text, i + len(LEDGER_HEADING))
        e = m.start() if m else len(text)
        j = heading_at(text, STEP_LOG_HEADING)
        if j is not None and j < i:
            f = re.compile(r"```ya?ml\n.*?\n```[^\n]*\n?", re.S).search(text, i, e)
            if f:
                e = f.end()
        led = re.sub(r"```ya?ml\n.*?\n```", "", text[i:e], count=1, flags=re.S)
        text = text[:i] + text[e:]
    j = heading_at(text, STEP_LOG_HEADING)
    if j is not None:
        text = text[:j]
    out: dict[tuple[str, int], str] = {}
    seen: dict[str, int] = {}

    def keep(title: str, lines: list[str]) -> None:
        seen[title] = seen.get(title, 0) + 1
        out[(title, seen[title])] = "\n".join(lines).strip()

    title, lines = "", []
    for line in (text.rstrip("\n") + "\n" + led).splitlines():
        if line.startswith("## "):
            keep(title, lines)
            title, lines = line[3:].strip(), []
        else:
            lines.append(line.rstrip())
    keep(title, lines)
    return out


def _section_name(key: tuple[str, int]) -> str:
    t, k = key
    if not t:
        return "the top of the plan"
    return f'the "{t}" section' + (f" (number {k} of that name)" if k > 1 else "")


def scope_changes(approved: str, now: str) -> list[str]:
    """What changed in a plan's scope from the `approved` text to `now`, in
    plain words; [] when nothing did. The scope is everything above
    `## Step log`, and the `## Case ledger` section (its yaml block compared
    field by field)."""
    a, b = _scope_sections(approved), _scope_sections(now)
    out = []
    for t in list(a) + [t for t in b if t not in a]:
        name = _section_name(t)
        if t not in b:
            out.append(f"{name} (removed)")
        elif t not in a:
            out.append(f"{name} (added)")
        elif a[t] != b[t]:
            out.append(name)
    try:
        was = _ledger_from_text(approved, "the approved plan")
    except StageError:
        was = None
    try:
        led = _ledger_from_text(now, "plan.md")
    except StageError as exc:
        if was is None:
            return out
        why = "it is gone" if "has no" in str(exc) else "it can no longer be read"
        return out + [f"the case ledger block ({why})"]
    if was is None:
        return out + ["the case ledger block (added)"]
    return out + [f"{k} in the case ledger" for k in sorted(set(was) | set(led), key=str)
                  if was.get(k) != led.get(k)]


def check_scope(ws: Path, case: Mapping[str, Any]) -> Optional[str]:
    """Check that the scope part of the finding's approved plan.md still
    matches the copy kept when it was approved (plan.approved.md): the
    question, methods, rung, loop limits, predicted gain and side effects are
    what the go covered. Raises StageError when the scope changed, or when
    the copy is gone or changed: a scope change needs a new round, with a new
    plan and its own go. New entries in the step log are no change.

    Returns None when the scope was checked and holds. Returns a note, and
    checks nothing, when there is nothing to compare: a plan not approved
    (nothing is fixed yet), or one approved before Ascender kept the copy and
    changed since (an old study; its go still stands)."""
    ws = Path(ws)
    cid = case.get("case_id")
    plan = case.get("plan") or {}
    approved = plan.get("approved")
    if not approved or not plan.get("file"):
        return f"{cid}'s plan is not approved, so there is no fixed scope to check"
    plan_md = ws / plan["file"]
    if not plan_md.is_file():
        raise StageError(f"{plan['file']}, {cid}'s approved plan, is gone; put it back as it "
                         "was approved")
    if _sha(plan_md) == approved.get("sha256"):
        return None                              # not changed at all
    if not approved.get("copy"):
        return (f"{cid}'s plan was approved before Ascender kept a copy of it, so its scope "
                "was not checked")
    copy = ws / approved["copy"]
    if not copy.is_file():
        raise StageError(f"{approved['copy']}, the copy of {cid}'s approved plan, is gone, so "
                         "its scope can't be checked. Put plan.md back as it was approved, or "
                         "start a new round with a new plan and its own go")
    if _sha(copy) != approved.get("sha256"):
        raise StageError(f"{approved['copy']} is not the plan that was approved (it changed "
                         "after the go), so the scope can't be checked. Start a new round "
                         "with a new plan and its own go")
    changed = scope_changes(copy.read_text(encoding="utf-8"),
                            plan_md.read_text(encoding="utf-8"))
    if changed:
        raise StageError(
            f"{cid}'s plan.md changed its scope after its go: {'; '.join(changed)}. The go "
            f"covered everything above `{STEP_LOG_HEADING}` and the case ledger block, so a "
            "scope change needs a new round, with a new plan and its own go. Or put the "
            f"scope back as it was ({approved['copy']}). Adding to the step log is fine.")
    return None


def _plan_approved_under_rule(ws: Path, q: store.LocalWorkQueue, case: dict[str, Any],
                              sp: Path, used: Mapping[str, Any], evs: list[dict], *, by: str,
                              tools: tools_mod.StudyTools, body: bytes) -> dict[str, Any]:
    """The plan in case["plan"], approved under the standing rule (its
    approval just used): recorded as the owner's go is, with the rule's
    record in place of the owner's name, and the case moves on to Run.
    `body` is plan.md's bytes, read once before the rule's approval was
    used; they become plan.approved.md."""
    at = ledger.now_text()
    plan = case["plan"]
    rec = _rule_rec("plan", used, at)
    plan["item_id"], plan["short_code"] = None, None
    copy = _keep_approved_copy(ws, plan, body)
    plan["approved"] = dict(rec, sha256=plan["sha256"], frozen=list(FROZEN), copy=copy)
    case["approvals"].append(rec)
    tools.set_study_state(sp, "running", by=standing_rule.WHO)
    evs = list(evs) + [_ev("plan-approved", case, who=standing_rule.WHO,
                           source=standing_rule.SOURCE, at=at,
                           detail={"sha256": plan["sha256"], "short_code": None,
                                   "item_id": None, "rung": case.get("rung"),
                                   "launches_approved": 0, "copy": copy,
                                   "note": "approved under the standing rule; it approves "
                                           "no launch", **_rule_detail(rec)})]
    ev = _stage(ws, case, "run", by=standing_rule.WHO, source=standing_rule.SOURCE, at=at,
                why="plan approved under the standing rule")
    q.save(case)
    q.add_events(case["case_id"], evs + ([ev] if ev else []))
    return {"state": "approved-under-rule", "case": case,
            "why": [f"by Ascender, under the standing rule {rec['rule_by']} turned on on "
                    f"{str(rec['rule_on_at'])[:10]} (event {rec['rule_event']}): "
                    f"{rec['why']}"]}


def _goal_moved(ws: Path, q: store.LocalWorkQueue, case: dict[str, Any], *, by: str
               ) -> Optional[str]:
    """Why the plan may not be approved: the finding's main goal changed
    after the plan was drafted for another (ascender.cases.main_goal). The
    finding goes back to Plan, and the plan's go card ends, so the plan is
    drafted again. None: the plan is for the main goal now."""
    from ascender.cases import main_goal
    why = main_goal.stale_plan(case)
    if why is None:
        return None
    plan = case["plan"]
    ev = _stage(ws, case, "plan", by=by, why=f"plan not approved: {why}")
    iid = plan.get("item_id")
    # These bytes are never recorded again: the plan is drafted again.
    plan["history"] = list(plan.get("history") or []) + [{
        "sha256": plan["sha256"], "item_id": iid, "dropped": ledger.now_text(),
        "for_goal": plan.get("goal_id")}]
    q.save(case)
    q.add_events(case["case_id"], [ev] if ev else [])
    if iid:
        _supersede(ws, iid, by=by, result=f"superseded: {why}")
    return why


#: Why the plan can't be sent back once a run rests on it.
UNDER_A_RUN = "a run was approved or started under this plan; the plan can't change under it"


def plan_changeable(case: Mapping[str, Any]) -> tuple[bool, str]:
    """(ok, why): at the run's go, the plan may still change (findings guide
    design, owner 2026-11-25: "Change the plan" at the run's go; owner
    question bc). It is approved, and no run was approved or started under
    it: no launch, no launch or rung 3 approval, no rung 3 go. The same rule
    as ascender.guide._plan_changeable, which offers the button; a test
    holds the two equal."""
    if case.get("stage") != "run":
        return False, f"it is at {case.get('stage')}, not at the run's go"
    if not (case.get("plan") or {}).get("approved"):
        return False, "its plan is not approved"
    if case.get("launches") or (case.get("rung3") or {}).get("approved"):
        return False, UNDER_A_RUN
    if any(isinstance(a, Mapping) and a.get("kind") in ("launch", "rung3")
           for a in case.get("approvals") or []):
        return False, UNDER_A_RUN
    return True, "no run was approved or started under the plan yet"


def _exact_now() -> str:
    """Now, to the microsecond, as the runtime writes its times."""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sent_back(case: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The plan's newest send-back at the run's go (plan history), or None."""
    rows = [h for h in (case.get("plan") or {}).get("history") or []
            if isinstance(h, Mapping) and h.get("sent_back_at")]
    return rows[-1] if rows else None


def _time(text: Any) -> Optional[dt.datetime]:
    try:
        t = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.astimezone(dt.timezone.utc) if t.tzinfo is not None else None


def not_from_an_old_plan(ws: Path, case: Mapping[str, Any], sp: Path, prep_id: str,
                         appr: approvals_mod.LocalApprovals) -> None:
    """A run prepared before the plan was sent back was made for the old
    plan: it is never asked for, approved or started (findings guide design,
    owner 2026-11-25; owner question bc). Only a finding whose plan was sent
    back at the run's go is checked, so every other launch is as before. A
    preparation whose time can't be read is refused too."""
    back = _sent_back(case)
    if back is None:
        return
    # The exact time (microseconds, as the runtime's) when it was recorded;
    # else the seconds one, and a preparation in that second counts as before.
    sent = _time(back.get("sent_back_exact") or back.get("sent_back_at"))
    try:
        made = _time((appr.show(sp, prep_id) or {}).get("created_at"))
    except (tools_mod.ToolError, approvals_mod.ApprovalError, OSError, ValueError):
        made = None
    if sent is not None and made is not None and not back.get("sent_back_exact"):
        made = made.replace(microsecond=0)
    if sent is None or made is None or made <= sent:
        raise StageError(
            f"{prep_id} was prepared before the plan was sent back on "
            f"{back.get('sent_back_at')} (or its time can't be read), so it is for the old "
            "plan; prepare the run again from the new plan")


def review_plan(ws: Path, case_id: str, decision: str, *, source: str,
                who: Optional[str] = None, quote: Optional[str] = None,
                item: Optional[str] = None, note: Optional[str] = None,
                tools: Optional[tools_mod.StudyTools] = None,
                appr: Optional[approvals_mod.LocalApprovals] = None,
                environ: Optional[Mapping[str, str]] = None,
                answer_digest: Optional[str] = None,
                answering: Optional[str] = None) -> dict[str, Any]:
    """The owner's plan review: approve (needs a go, used once), edit,
    rework or deny. Each is an event. Rework also works at the run's go,
    while no run was approved or started under the plan (plan_changeable;
    findings guide design, owner 2026-11-25, "Change the plan")."""
    if decision not in REVIEWS:
        raise StageError(f"decision is one of {REVIEWS}")
    _human(source, who, f"a plan review ({decision})", environ)
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    if decision == "rework" and case.get("stage") == "run":
        res = _send_back_at_run(ws, q, case, source=source, who=who, item=item, note=note,
                                tools=tools, appr=appr, environ=environ)
        _note_marks(ws, case_id, note, who=who, source=source, environ=environ)
        return res
    _need(case, "plan-review")
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    appr = appr or approvals_mod.local(ws, tools, environ)
    plan = case["plan"]
    plan_md = ws / plan["file"]
    body = plan_md.read_bytes()          # read once: these bytes are the ones approved
    now_sha = hashlib.sha256(body).hexdigest()
    at = ledger.now_text()
    if decision == "approve":
        stale = _goal_moved(ws, q, case, by=f"ascender case review ({who or source})")
        if stale:
            raise StageError(f"{case_id}'s plan can't be approved: {stale}")
        if now_sha != plan["sha256"]:
            raise StageError("plan.md changed since its card was made; record the owner's edit "
                             "(`--decision edit`) or draft it again")
        facts = appr.check_go(case, ws / plan["study"], "plan", plan_md, item=item,
                              quote=quote, who=who, source=source)
        appr.use_go(case, facts, for_what=f"plan approval of {case_id}")
        case = q.get(case_id)
        rec = {"kind": "plan", "who": facts["who"], "at": at, "source": facts["source"],
               "short_code": facts["short_code"], "item_id": facts.get("item_id"),
               "subject_digest": facts.get("subject_digest")}
        copy = _keep_approved_copy(ws, plan, body)
        case["plan"]["approved"] = dict(rec, sha256=now_sha, frozen=list(FROZEN), copy=copy)
        case["approvals"].append(rec)
        tools.set_study_state(ws / plan["study"], "running", by=facts["who"])
        evs = [_ev("plan-approved", case, who=facts["who"], source=facts["source"], at=at,
                   detail={"sha256": now_sha, "short_code": facts["short_code"],
                           "item_id": facts.get("item_id"), "rung": case.get("rung"),
                           "launches_approved": 0, "copy": copy,
                           "note": "a plan's go approves no launch"})]
        ev = _stage(ws, case, "run", by=facts["who"], source=facts["source"], at=at,
                    why="plan approved")
        q.save(case)
        q.add_events(case_id, evs + ([ev] if ev else []))
        _spend_card(ws, plan.get("item_id"), facts, what="plan", answering=answering)
        return {"state": "approved", "case": case}
    who = str(who or "").strip()
    if not who:
        raise StageError("say who chose")
    if decision == "edit":
        if now_sha == plan["sha256"]:
            raise StageError("plan.md is unchanged; edit it first, then record the edit")
        q.add_events(case_id, [_ev("plan-edited", case, who=who, source=source, at=at,
                                   detail={"from": plan["sha256"], "to": now_sha,
                                           "note": note, "item_id": item})])
        if item:
            inbox.mark_handled(ws, item, by="ascender case review", result="plan edited",
                               answer_digest=answer_digest)
        _note_marks(ws, case_id, note, who=who, source=source, environ=environ)
        out = record_plan(ws, case_id, by=f"after {who}'s edit", tools=tools, appr=appr)
        return {"state": "edited", "item_id": out.get("item_id"), "case": out["case"]}
    if decision == "rework":
        from ascender.cases import exits as exits_mod
        esc_to = exits_mod.set_sent_back(case, who=who, at=at, note=note)
        ev = _stage(ws, case, "plan", by=who, source=source, at=at, why="plan sent back")
        q.save(case)
        q.add_events(case_id, [_ev("plan-reworked", case, who=who, source=source, at=at,
                                   detail={"sha256": plan["sha256"], "note": note,
                                           "item_id": item,
                                           **({"escalation_sent_back": esc_to} if esc_to
                                              else {})})] + ([ev] if ev else []))
        _note_marks(ws, case_id, note, who=who, source=source, environ=environ)
        return {"state": "reworked", "case": case}
    # deny
    reason = note or "the owner denied the plan"
    tools.set_study_state(ws / plan["study"], "denied", reason=reason, by=who)
    q.add_events(case_id, [_ev("plan-denied", case, who=who, source=source, at=at,
                               detail={"sha256": plan["sha256"], "note": note,
                                       "item_id": item})])
    case = q.get(case_id)
    _close(ws, case, as_="denied", reason=reason, who=who, source=source, tools=tools, at=at)
    return {"state": "denied", "case": q.get(case_id)}


def _note_marks(ws: Path, case_id: str, note: Optional[str], *, who: Optional[str],
                source: str, environ: Optional[Mapping[str, str]]) -> list[dict[str, Any]]:
    """The pins and vetoes ("pin lead N", "veto lead N") in the owner's note
    on a plan, applied to the finding's leads list (leads.from_note)."""
    if not note or not str(who or "").strip():
        return []
    return leads_mod.from_note(ws, case_id, note, who=str(who), source=source,
                               environ=environ)[0]


#: The inbox kind of a launch's go card (the runtime names it so; ascender.inbox).
LAUNCH_ITEM = "launch-approval"


def _send_back_at_run(ws: Path, q: store.LocalWorkQueue, case: dict[str, Any], *, source: str,
                      who: Optional[str], item: Optional[str], note: Optional[str],
                      tools: Optional[tools_mod.StudyTools],
                      appr: Optional[approvals_mod.LocalApprovals],
                      environ: Optional[Mapping[str, str]]) -> dict[str, Any]:
    """The owner sends an approved plan back at the run's go (the module
    docstring, "Change the plan at the run's go"). review_plan already
    checked the source (_human). Every check runs before the first write."""
    cid = case["case_id"]
    _need(case, "run")                       # open, not paused, not waiting at rung 3
    if source not in ledger.LIVE_SOURCES or item is not None:
        raise StageError("at the run's go, a plan is sent back in chat or on the page, by "
                         "someone present, not from an inbox item")
    who = str(who or "").strip()
    if not who or who.startswith("<") or "\n" in who:
        raise StageError("say who chose: the person's name")
    if who.lower() in ledger.NOT_A_PERSON:
        raise StageError(f"`{who}` is not a person: only the owner sends a plan back")
    ok, why = plan_changeable(case)
    if not ok:
        raise StageError(f"{cid}'s plan can't be sent back: {why}")
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    appr = appr or approvals_mod.local(ws, tools, environ)
    # The runtime's own records too: an approval not copied into case.json
    # yet still counts as a run approved under this plan.
    for s in case.get("studies") or []:
        if appr.launch_approvals(ws / s["path"]):
            raise StageError(f"{cid}'s plan can't be sent back: {UNDER_A_RUN} (the runtime "
                             f"records a launch approval in {s['path']})")
    plan = case["plan"]
    at = ledger.now_text()
    tools.set_study_state(ws / plan["study"], "planning", by=who)
    exact = _exact_now()          # a run prepared up to now was for the old plan
    # The study is used again: its approved copy is kept, never written over.
    n = 1 + sum(1 for h in plan.get("history") or []
                if isinstance(h, Mapping) and h.get("sent_back_at"))
    approved = set_copy_aside(ws, plan["approved"], f"plan.approved-sent-back-{n}")
    plan["history"] = list(plan.get("history") or []) + [{
        "sha256": plan["sha256"], "approved": approved, "sent_back_at": at,
        "sent_back_exact": exact, "sent_back_by": who, "note": note}]
    plan["approved"] = None
    from ascender.cases import exits as exits_mod
    esc_to = exits_mod.set_sent_back(case, who=who, at=at, note=note)
    ev = _stage(ws, case, "plan", by=who, source=source, at=at,
                why="plan sent back at the run's go, before any run")
    q.save(case)
    q.add_events(cid, [_ev("plan-reworked", case, who=who, source=source, at=at,
                           detail={"sha256": plan["sha256"], "note": note, "item_id": None,
                                   "after_approval": True,
                                   "approved_copy": (approved or {}).get("copy"),
                                   **({"escalation_sent_back": esc_to} if esc_to else {})})]
                 + ([ev] if ev else []))
    # Its open launch cards were for the old plan (also one answered and not
    # acted on yet: the send-back is the newer choice).
    for it in inbox.items(ws):
        if it.get("kind") == LAUNCH_ITEM and it.get("case_id") == cid \
                and inbox.status(ws, it) != "handled":
            _supersede(ws, str(it["item_id"]), by=f"ascender case review ({who})",
                       result=f"superseded: {who} sent the plan back")
    return {"state": "reworked", "case": case, "after_approval": True}


# --------------------------------------------------------------------------- #
# Run: launches go through the runtime, each with its own go
# --------------------------------------------------------------------------- #


def _all_studies(ws: Path) -> list[tuple[dict[str, Any], Path]]:
    out = []
    for c in _q(ws).all():
        for s in c.get("studies") or []:
            out.append((c, Path(ws) / s["path"]))
    return out


def _lifecycle(st: Mapping[str, Any]) -> Any:
    """A run's reported lifecycle state (accepted, running, cancel_requested,
    ...), which IN_FLIGHT and RUN_FINISHED name; the runtime's stored state
    (reserved, spawning, exited) is not one of them."""
    return st.get("lifecycle") or st.get("state")


def simulator_busy(ws: Path, appr: approvals_mod.LocalApprovals) -> list[str]:
    """Simulator runs in flight in any case on this machine."""
    busy = []
    for c, sp in _all_studies(ws):
        if not (sp / "study.json").is_file():
            continue
        for a in appr.launch_approvals(sp):
            if a.get("capability") in SIM_CAPABILITIES and a.get("invocation") \
                    and a.get("state") not in (None, "completed", "failed", "cancelled",
                                               "rejected"):
                st = _lifecycle(appr.status(sp, a["invocation"]))
                if st in IN_FLIGHT:
                    busy.append(f"{c['case_id']}: {a['invocation']} ({st})")
    return busy


def _estimate(case: Mapping[str, Any], prep: Optional[Mapping[str, Any]] = None) -> Any:
    """The cost estimate a launch is checked against and recorded with
    (standing_rule.launch_estimate): for a simulator run (`prep`, its
    preparation), the one Ascender computed and wrote into it (ascender/sim/
    cost.py), never the plan's text; for any other launch, or with no
    preparation, the plan's cost estimate, as written."""
    plan = ((case.get("plan") or {}).get("fields") or {}).get("cost_estimate")
    if prep is None:
        return plan
    return standing_rule.launch_estimate(_capability(prep), prep.get("record"), plan)


def _write_estimate(case: dict[str, Any], prep_id: str, est: Any) -> bool:
    """Write a simulator run's computed estimate into the plan's record
    (case["plan"]["cost_computed"][prep_id]), so the plan shows what Ascender
    computed. True when it changed."""
    from ascender.sim import cost as cost_mod
    plan = case.get("plan")
    if not isinstance(plan, dict) or not cost_mod.is_computed(est):
        return False
    got = plan.setdefault("cost_computed", {})
    if got.get(prep_id) == est:
        return False
    got[prep_id] = dict(est)
    return True


def run_warnings(prep: Mapping[str, Any]) -> list[str]:
    """The warnings the blis adapter gave the value a simulator run sets (a
    value outside the ones BLIS was tested on), from its preparation's
    material."""
    mat = ((prep.get("record") or {}).get("material") or {}).get("adapter_material") or {}
    return [str(w) for w in mat.get("warnings") or [] if str(w).strip()]


def _write_run_warnings(case: dict[str, Any], prep_id: str, prep: Mapping[str, Any]) -> bool:
    """Write a simulator run's own warnings into the plan's record
    (case["plan"]["run_warnings"][prep_id]): the draft answer of the round
    must carry them once the run was launched (exits.draft_warning_problems),
    whatever value the plan named. True when it changed."""
    plan = case.get("plan")
    warns = run_warnings(prep)
    if not isinstance(plan, dict) or not warns:
        return False
    got = plan.setdefault("run_warnings", {})
    if got.get(prep_id) == warns:
        return False
    got[prep_id] = warns
    return True


def _capability(prep: Mapping[str, Any]) -> Any:
    return (prep.get("record") or {}).get("capability") or prep.get("capability")


def _rule_runs_before(ws: Path, case: Mapping[str, Any], appr: approvals_mod.LocalApprovals,
                      prep_id: str) -> int:
    """How many of this finding's launches, other than `prep_id`, were
    approved under the standing rule: every study's runtime record, and the
    case's own copy (one run per finding, standing_rule.py). Each approval
    is counted once, by its ID."""
    seen = set()
    for s in case.get("studies") or []:
        for a in appr.launch_approvals(Path(ws) / s["path"]):
            if a.get("source") == standing_rule.SOURCE and a.get("prep_id") != prep_id:
                seen.add(a.get("approval_id") or ("prep", a.get("prep_id")))
    for a in case.get("approvals") or []:
        if a.get("kind") == "launch" and a.get("source") == standing_rule.SOURCE \
                and a.get("prep_id") != prep_id:
            seen.add(a.get("approval_id") or ("prep", a.get("prep_id")))
    return len(seen)


def _launch_grant(ws: Path, case: Mapping[str, Any], sp: Path, prep_id: str,
                  appr: approvals_mod.LocalApprovals) -> standing_rule.Grant:
    """The standing rule's answer for this launch (standing_rule.check_launch
    decides). With the rule off, the preparation is not even read."""
    if not standing_rule.covers(ws, standing_rule.LAUNCH).ok:
        return standing_rule.check_launch(ws, capability=None, estimate_text=_estimate(case),
                                          runs_before=0)
    prep = appr.show(sp, prep_id)
    return standing_rule.check_launch(ws, capability=_capability(prep),
                                      estimate_text=_estimate(case, prep),
                                      runs_before=_rule_runs_before(ws, case, appr, prep_id))


#: The most bytes a launch card's note may have (the runtime's
#: approval.MAX_NOTE_BYTES): the "Why this asks you" block is added only
#: when it fits; the one line above it always is.
NOTE_BYTES = 2000
#: Whose cost estimate a launch's card shows: Ascender's own for a simulator
#: run (computed, ascender/sim/cost.py), else the plan's.
WHOSE_ESTIMATE = {True: "Ascender's computed estimate", False: "the plan's estimate"}


def cost_note(ws: Path, case: Mapping[str, Any], why: str,
              grant: Optional[standing_rule.Grant] = None, estimate: Any = None) -> str:
    """What a launch's go card says about cost (findings guide design, owner
    2026-11-25): the plan's estimate, why it asks, and the past runs' costs
    in one line (ascender.guide). With the standing rule's `grant` refusing
    this very reason, the "Why this asks you" block follows (issue #36).
    `estimate`: a simulator run's computed estimate (_estimate with its
    preparation); None reads the plan's."""
    from ascender import guide
    computed = standing_rule.is_computed(estimate)
    raw = guide.parse_estimate(estimate).get("text") if computed else _estimate(case)
    est = _cut(" ".join(str(raw or "").split()) or "none given", 400)
    lines = ["### What this run costs", "",
             f"- {WHOSE_ESTIMATE[computed]}: {est}",
             f"- why this asks you: {_cut(' '.join(str(why).split()), 900)}",
             f"- {_cut(guide.cost_history_line(guide.read_run_costs(ws)), 400)}", ""]
    block = standing_rule.why_lines(grant.explain()) \
        if grant is not None and not grant.ok and grant.why == why \
        and grant.gate == standing_rule.CHECK else []
    if block and len("\n".join(lines + block + [""]).encode("utf-8")) <= NOTE_BYTES:
        lines += block + [""]
    return "\n".join(lines)


def _cut(text: str, limit: int) -> str:
    """`text` cut to at most `limit` bytes (UTF-8), saying so. The runtime
    refuses a card note over 2000 bytes; a long plan estimate must never stop
    the owner's card from being written (step 2 review). The plan file holds
    the whole text."""
    b = text.encode("utf-8")
    if len(b) <= limit:
        return text
    mark = " ... (cut; the plan has all of it)"
    return b[:limit - len(mark.encode("utf-8"))].decode("utf-8", "ignore") + mark


def ask_launch(ws: Path, case_id: str, prep_id: str, *, study: Optional[str] = None,
               appr: Optional[approvals_mod.LocalApprovals] = None,
               by: str = "ascender case ask-launch") -> dict[str, Any]:
    """A prepared launch: approved under the standing rule and started, when
    the rule approves it (a simulator run under the cost limit); otherwise its
    card goes in the inbox (the runtime writes it), with what it costs and
    why it asks."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    _need(case, "run")
    appr = appr or approvals_mod.local(ws)
    sp = study_path(ws, case, study)
    not_from_an_old_plan(ws, case, sp, prep_id, appr)
    grant = _launch_grant(ws, case, sp, prep_id, appr)
    why = grant.why
    prep = appr.show(sp, prep_id)
    est = _estimate(case, prep)
    wrote = _write_estimate(case, prep_id, est)
    if _capability(prep) in SIM_CAPABILITIES:
        wrote = _write_run_warnings(case, prep_id, prep) or wrote
    if wrote:
        q.save(case)
    if grant.ok:
        try:
            res = appr.approve_launch_under_rule(sp, prep_id, estimate_text=est)
        except approvals_mod.ApprovalError as exc:
            why = str(exc)                       # not approved under the rule: as before
        else:
            sync(ws, case_id, appr=appr, by=by)
            out = dict(res, state="approved-under-rule", launched=None,
                       why=[grant.text()])
            try:
                out["launched"] = launch(ws, case_id, prep_id, by=by, study=study, appr=appr)
            except StageError as exc:
                out["why"].append(f"approved under the standing rule; not launched yet: {exc}")
            return out
    card = appr.ask_launch(case, sp, prep_id, note=cost_note(
        ws, case, why, grant, estimate=est if _capability(prep) in SIM_CAPABILITIES else None))
    if not grant.ok and why == grant.why and card.get("item_path"):
        case = q.get(case_id)
        keep_why(case, Path(card["item_path"]).stem, grant)
        q.save(case)
    return card


def approve_launch(ws: Path, case_id: str, prep_id: str, *, source: str,
                   code: Optional[str] = None, quote: Optional[str] = None,
                   who: Optional[str] = None, study: Optional[str] = None,
                   appr: Optional[approvals_mod.LocalApprovals] = None,
                   environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner's go for one launch, recorded by the runtime (single use)."""
    q = _q(ws)
    case = q.get(case_id)
    _need(case, "run")
    appr = appr or approvals_mod.local(ws, environ=environ)
    sp = study_path(ws, case, study)
    not_from_an_old_plan(Path(ws), case, sp, prep_id, appr)
    res = appr.approve_launch(sp, prep_id, source=source, code=code, quote=quote, who=who)
    sync(ws, case_id, appr=appr)
    return res


def launch(ws: Path, case_id: str, prep_id: str, *, by: str, study: Optional[str] = None,
           appr: Optional[approvals_mod.LocalApprovals] = None) -> dict[str, Any]:
    """Start a launch the owner approved (chat or inbox), or one approved
    under the standing rule while the rule still approves it. One simulator
    run at a time on this machine, across all cases."""
    q = _q(ws)
    case = q.get(case_id)
    _need(case, "run")
    appr = appr or approvals_mod.local(ws)
    sp = study_path(ws, case, study)
    not_from_an_old_plan(Path(ws), case, sp, prep_id, appr)
    prep = appr.show(sp, prep_id)
    cap = _capability(prep)
    if (prep.get("approval") or {}).get("source") == standing_rule.SOURCE:
        # Approved under the standing rule: it starts only while the rule
        # still approves it (on, and the run still under the limit).
        g = standing_rule.check_launch(Path(ws), capability=cap,
                                       estimate_text=_estimate(case, prep),
                                       runs_before=_rule_runs_before(ws, case, appr, prep_id))
        if not g.ok:
            raise StageError(f"{prep_id} was approved under the standing rule, which does not "
                             f"approve it now: {g.why}. Prepare it again and ask for the "
                             f"owner's go (`ascender case ask-launch {case_id} --prep <new "
                             "prep>`).")
    if cap in SIM_CAPABILITIES:
        busy = simulator_busy(ws, appr)
        from ascender.sim import lock as lock_mod
        held = lock_mod.holder(Path(ws))
        if held:
            busy.append(lock_mod.words(held))
        if busy:
            raise StageError("a simulator run is already going on this machine, so this one "
                             "waits: " + "; ".join(busy))
    res = appr.launch(sp, prep_id)
    sync(ws, case_id, appr=appr, by=by)
    return res


def sync(ws: Path, case_id: str, *, appr: Optional[approvals_mod.LocalApprovals] = None,
         by: str = "ascender case sync") -> dict[str, Any]:
    """Copy every launch approval and launch from the runtime into the case.
    Cost is the plan's estimate, marked "not measured". Each finished
    simulator run adds its line to guide/run-costs.jsonl (module docstring:
    this is the run's collect step; once per run)."""
    from ascender import guide
    q = _q(ws)
    case = q.get(case_id)
    appr = appr or approvals_mod.local(ws)
    plan_estimate = _estimate(case)
    computed = ((case.get("plan") or {}).get("cost_computed") or {})
    evs = []
    finished = []
    for s in case.get("studies") or []:
        sp = Path(ws) / s["path"]
        for a in appr.launch_approvals(sp):
            rec = {"kind": "launch", "approval_id": a["approval_id"], "who": a["who"],
                   "at": a["approved_at"], "source": a["source"],
                   "short_code": a["short_code"], "prep_id": a["prep_id"],
                   "item_id": a.get("inbox_item"), "study": s["path"]}
            rule = a["source"] == standing_rule.SOURCE
            if rule:
                rec.update(rule_event=a.get("rule_event"), rule_by=a.get("rule_by"),
                           rule_on_at=a.get("rule_on_at"), why=a.get("rule_why"))
            if not any(x.get("approval_id") == a["approval_id"] for x in case["approvals"]):
                case["approvals"].append(rec)
                evs.append(_ev("launch-approved", case, who=str(a["who"]),
                               source=a["source"] if a["source"] in ledger.HUMAN_SOURCES
                               or rule else "agent", key=["approval", a["approval_id"]],
                               detail={k: rec[k] for k in ("approval_id", "prep_id",
                                                           "short_code", "item_id")
                                       + (("rule_event", "rule_by", "rule_on_at")
                                          if rule else ())}))
            if not a.get("invocation"):
                continue
            st = appr.status(sp, a["invocation"])
            secs = (st.get("time") or {}).get("elapsed_s") if st.get("terminal") else None
            estimate = plan_estimate
            if a.get("capability") in SIM_CAPABILITIES:
                # Ascender's own estimate for this run (written at ask_launch),
                # else read from its preparation; never the plan's text.
                estimate = computed.get(a["prep_id"])
                if estimate is None:
                    estimate = _estimate(case, appr.show(sp, a["prep_id"]))
                    _write_estimate(case, a["prep_id"], estimate)
            spend = st.get("spend") if isinstance(st.get("spend"), Mapping) else {}
            row = {"inv_id": a["invocation"], "prep_id": a["prep_id"],
                   "capability": a.get("capability"), "rung": case.get("rung"),
                   "state": _lifecycle(st), "started_at": st.get("created_at"),
                   "ended_at": st.get("ended_at"), "seconds": secs,
                   "cost": None, "cost_estimate": estimate,
                   "cost_note": "not measured: the runtime records no cost; this is "
                                + ("Ascender's computed estimate"
                                   if standing_rule.is_computed(estimate)
                                   else "the plan's estimate"),
                   "approved_by": a["who"], "approval_source": a["source"],
                   "launched_unattended": a.get("launched_unattended"), "study": s["path"],
                   "reported_dollars": spend.get("reported_usd"),
                   "reported_completeness": spend.get("completeness")}
            old = next((x for x in case["launches"] if x.get("inv_id") == row["inv_id"]), None)
            if old is None:
                case["launches"].append(row)
                evs.append(_ev("launch", case, who=by, source="agent",
                               key=["launch", row["inv_id"]],
                               detail={k: row[k] for k in ("inv_id", "prep_id", "capability",
                                                           "rung", "approved_by",
                                                           "approval_source",
                                                           "launched_unattended",
                                                           "cost_estimate", "cost_note")}))
            else:
                old.update(row)
            if row["capability"] in SIM_CAPABILITIES and st.get("terminal") \
                    and row["state"] in RUN_FINISHED:
                finished.append(row)
    q.save(case)
    q.add_events(case_id, evs)
    for row in finished:
        try:
            guide.append_run_cost(ws, guide.run_cost_line(
                case_id=case_id, kind=str(row["capability"]), inv_id=row["inv_id"],
                state=str(row["state"]), estimate_text=row.get("cost_estimate"),
                started_at=row["started_at"], ended_at=row["ended_at"],
                dollars=row.get("reported_dollars"), recorded_by=by))
        except guide.GuideError as exc:
            raise StageError(f"{case_id}: the cost of {row['inv_id']} is not recorded: "
                             f"{exc}") from None
    return case


#: A simulator run that ran and ended: its cost is recorded. One that never
#: started (not_launched, rejected) costs nothing and is not a run.
RUN_FINISHED = ("completed", "failed", "cancelled")


# --------------------------------------------------------------------------- #
# Draft answer, final answer
# --------------------------------------------------------------------------- #


def draft_ready(ws: Path, case_id: str, *, by: str, study: Optional[str] = None,
                tools: Optional[tools_mod.StudyTools] = None,
                appr: Optional[approvals_mod.LocalApprovals] = None) -> dict[str, Any]:
    """The study's draft answer goes to the inbox; it becomes final only after
    the owner's go. Under the standing rule, Ascender approves it itself (no
    item) and it becomes final now (module docstring). First, the plan's
    scope must still be the one its go covered (check_scope): a changed
    scope is refused before anything is written."""
    ws = Path(ws)
    case = _q(ws).get(case_id)
    _need(case, "run", "draft-answer")
    note = check_scope(ws, case)
    res = _draft_ready(ws, case_id, by=by, study=study, tools=tools, appr=appr)
    if note:
        res["why"] = list(res.get("why") or []) + [note]
    return res


def _draft_ready(ws: Path, case_id: str, *, by: str, study: Optional[str],
                 tools: Optional[tools_mod.StudyTools],
                 appr: Optional[approvals_mod.LocalApprovals]) -> dict[str, Any]:
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    _need(case, "run", "draft-answer")
    tools = tools or tools_mod.StudyTools(workspace=ws)
    appr = appr or approvals_mod.local(ws, tools)
    sp = study_path(ws, case, study)
    draft = sp / "draft" / "answer.json"
    if not draft.is_file():
        raise StageError(f"no draft answer at {draft}")
    from ascender.cases import exits as exits_mod
    # The run was collected before its answer was drafted: copy it in now,
    # so its cost line is written (module docstring, "The cost record"), and
    # so the warnings of a run launched this round are checked below.
    case = sync(ws, case_id, appr=appr, by=f"ascender case draft ({by})")
    unnamed = exits_mod.draft_problems(case, draft.read_text(encoding="utf-8"))
    if unnamed:
        raise StageError(f"{draft} does not name each idea this round could not test "
                         "(`ascender case untested`): name it as untested, with the reason, "
                         "for the operators: " + "; ".join(unnamed))
    unwarned = exits_mod.draft_warning_problems(case, draft.read_text(encoding="utf-8"))
    if unwarned:
        esc = case.get("escalation") or {}
        for_what = (f"the simulator run this round is for (lead {esc.get('lead')})"
                    if esc.get("to") == "simulator"
                    else "the plan's settings and the value its run set")
        raise StageError(f"{draft} does not carry each warning sim_check gave {for_what}: "
                         "copy each into the answer, word for word, so the operators see "
                         "how sure BLIS's answer is: " + "; ".join(unwarned))
    digest = _sha(draft)
    for r in case.get("rounds") or []:
        if (r.get("draft") or {}).get("sha256") == digest:
            raise StageError(f"{draft} is the draft answer set aside when the finding was "
                             f"reopened (round {r.get('round')}); its go was used then, so "
                             "draft it again")
    old = case.get("draft") or {}
    rule = standing_rule.check_draft(ws)
    said = _owner_said(ws, case, "draft", digest) if rule.ok else None
    same = old.get("sha256") == digest and case["stage"] == "draft-answer"
    if same and said:
        return {"state": "already", "item_id": old.get("item_id"), "case": case,
                "why": [f"asks you: {said}"]}
    if same and not rule.ok:
        return {"state": "already", "item_id": old.get("item_id"), "case": case}
    asks: list[str] = []
    if said:
        asks.append(f"asks you: {said}")         # the owner's say first: as before
    elif rule.ok:
        try:
            used = appr.use_rule_go(case, sp, "draft", draft,
                                    for_what=f"draft answer of {case_id}")
        except approvals_mod.ApprovalError as exc:
            if same:
                return {"state": "already", "item_id": old.get("item_id"), "case": case,
                        "why": [f"asks you: {exc}"]}
            asks.append(f"asks you: {exc}")      # not approved under the rule: as before
        else:
            return _draft_approved_under_rule(ws, q, case_id, sp, draft, digest, used,
                                              by=by, tools=tools)
    card = appr.ask_go(case, sp, "draft", draft)
    iid = Path(card["item_path"]).stem
    _own_item(ws, case, iid, "draft answer")
    if not said and not rule.ok:
        keep_why(case, iid, rule)
    tools.set_study_state(sp, "draft_review", by=by)
    if old.get("item_id") and old["item_id"] != iid:
        _supersede(ws, old["item_id"], by=f"ascender case draft ({by})",
                   result=f"superseded: the draft changed (now {iid})")
    case["draft"] = {"study": str(sp.relative_to(ws)), "file": str(draft.relative_to(ws)),
                     "sha256": digest, "item_id": iid, "short_code": card.get("short_code"),
                     "at": ledger.now_text()}
    ev = _stage(ws, case, "draft-answer", by=by, why="draft answer in the inbox")
    q.save(case)
    q.add_events(case_id, [ev] if ev else [])
    return {"state": "drafted", "item_id": iid, "case": case, "why": asks}


def _draft_approved_under_rule(ws: Path, q: store.LocalWorkQueue, case_id: str, sp: Path,
                               draft: Path, digest: str, used: Mapping[str, Any], *, by: str,
                               tools: tools_mod.StudyTools) -> dict[str, Any]:
    """The draft, approved under the standing rule (its approval just used),
    becomes the final answer: copied by finalize_answer, which checks that
    approval again first. Recorded as the owner's go is, with the rule's
    record in place of the owner's name; the case moves on to Verdict."""
    tools.set_study_state(sp, "draft_review", by=by)
    fin = tools.finalize(sp, go_id=str(used["detail"]["go_id"]))
    case = q.get(case_id)
    old = case.get("draft") or {}
    if old.get("item_id"):
        _supersede(ws, old["item_id"], by=f"ascender case draft ({by})", result=RULE_SUPERSEDED)
    at = ledger.now_text()
    rec = _rule_rec("draft", used, at)
    review = dict(fin["go"])
    case["draft"] = {"study": str(sp.relative_to(ws)), "file": str(draft.relative_to(ws)),
                     "sha256": digest, "item_id": None, "short_code": None, "at": at,
                     "under_standing_rule": True}
    final = Path(fin["final"])
    case["answer"] = {"study": str(sp.relative_to(ws)), "file": str(final.relative_to(ws)),
                      "sha256": fin["sha256"], "review": review}
    case["approvals"].append(rec)
    ev = _stage(ws, case, "verdict", by=standing_rule.WHO, source=standing_rule.SOURCE, at=at,
                why="draft answer approved under the standing rule")
    q.save(case)
    q.add_events(case_id, [_ev("draft-approved", case, who=standing_rule.WHO,
                               source=standing_rule.SOURCE, at=at,
                               key=["draft", fin["sha256"]],
                               detail={"sha256": fin["sha256"], "review": review,
                                       "short_code": None, **_rule_detail(rec)})]
                 + ([ev] if ev else []))
    return {"state": "approved-under-rule", "case": case,
            "why": [f"by Ascender, under the standing rule {rec['rule_by']} turned on on "
                    f"{str(rec['rule_on_at'])[:10]} (event {rec['rule_event']}): "
                    f"{rec['why']}"]}


def return_draft(ws: Path, case_id: str, *, who: str, source: str, note: Optional[str],
                 item: Optional[str] = None, tools: Optional[tools_mod.StudyTools] = None,
                 environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner sends the draft answer back: the study runs again."""
    _human(source, who, "sending a draft back", environ)
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    _need(case, "draft-answer")
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    tools.set_study_state(ws / case["draft"]["study"], "running", by=who)
    ev = _stage(ws, case, "run", by=who, source=source, why="draft sent back")
    q.save(case)
    q.add_events(case_id, [_ev("draft-returned", case, who=who, source=source,
                               detail={"sha256": case["draft"]["sha256"], "note": note,
                                       "item_id": item})] + ([ev] if ev else []))
    return {"state": "returned", "case": case}


def finalize(ws: Path, case_id: str, *, source: str, item: Optional[str] = None,
             quote: Optional[str] = None, who: Optional[str] = None,
             tools: Optional[tools_mod.StudyTools] = None,
             appr: Optional[approvals_mod.LocalApprovals] = None,
             environ: Optional[Mapping[str, str]] = None,
             answering: Optional[str] = None) -> dict[str, Any]:
    """The owner's go on the draft answer: checked, used once (its row in
    the study's runtime database), then the draft is copied to final and
    the go's record goes into the case."""
    _human(source, who, "a draft answer's go", environ)
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    _need(case, "draft-answer")
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    appr = appr or approvals_mod.local(ws, tools, environ)
    d = case["draft"]
    sp, draft = ws / d["study"], ws / d["file"]
    if _sha(draft) != d["sha256"]:
        raise StageError("the draft changed since its card was made; send it to the inbox "
                         "again (`ascender case draft`)")
    facts = appr.check_go(case, sp, "draft", draft, item=item, quote=quote, who=who,
                          source=source)
    used = appr.use_go(case, facts, for_what=f"draft answer of {case_id}")
    # The copy rests on the go just used, checked before anything is copied.
    fin = tools.finalize(sp, go_id=str(used["detail"]["go_id"]))
    review = dict(fin["go"])
    case = q.get(case_id)
    at = ledger.now_text()
    final = Path(fin["final"])
    case["answer"] = {"study": d["study"], "file": str(final.relative_to(ws)),
                      "sha256": fin["sha256"], "review": review}
    case["approvals"].append({"kind": "draft", "who": facts["who"], "at": at,
                              "source": facts["source"], "short_code": facts["short_code"],
                              "item_id": facts.get("item_id")})
    ev = _stage(ws, case, "verdict", by=facts["who"], source=facts["source"], at=at,
                why="draft answer approved")
    q.save(case)
    q.add_events(case_id, [_ev("draft-approved", case, who=facts["who"],
                               source=facts["source"], at=at,
                               key=["draft", fin["sha256"]],
                               detail={"sha256": fin["sha256"], "review": review,
                                       "short_code": facts["short_code"]})]
                 + ([ev] if ev else []))
    _spend_card(ws, d.get("item_id"), facts, what="draft", answering=answering)
    return {"state": "final", "case": case}


# --------------------------------------------------------------------------- #
# Verdict and close
# --------------------------------------------------------------------------- #


def _study_state(tools: tools_mod.StudyTools, sp: Path) -> dict[str, Any]:
    try:
        return tools.study_state(sp)
    except tools_mod.ToolError as exc:
        return {"state": "unknown", "reason": str(exc)}


def verdict(ws: Path, case_id: str, *, level: str, reason: str, by: str,
            conditions: Optional[Mapping[str, Any]] = None,
            evidence_links: Optional[Sequence[str]] = None,
            workaround: Optional[bool] = None, missing: Optional[Sequence[str]] = None,
            reasons: Optional[Mapping[str, str]] = None, study: Optional[str] = None,
            tools: Optional[tools_mod.StudyTools] = None,
            environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Write verdict.json with one of the ten levels. It points at the final
    answer.json and its fingerprint, or stands alone with the reason from the
    study's status (pushback, no answer, denied). Unattended, "cant-tell" is
    refused before any verdict is written, and the owner is asked instead
    (_ask_cant_tell; module docstring)."""
    ws = Path(ws)
    if level not in LEVELS:
        raise StageError(f"level is one of {', '.join(LEVELS)}")
    if level == "cant-tell":
        name = unattended.which(environ)
        if name:
            try:
                asked = _ask_cant_tell(ws, case_id, reason=reason, missing=missing, by=by)
            except StageError as exc:
                # The leads are not closed yet (ascender.cases.exits): the owner
                # is not asked, and the study goes on first.
                raise StageError(
                    f"a \"can't tell\" verdict asks the owner, and this session runs "
                    f"unattended ({name} is set), so it is refused. No verdict was written, "
                    f"and the owner is not asked yet: {exc}") from None
            raise unattended.Refused(
                f"a \"can't tell\" verdict always asks the owner what would answer it and "
                f"whether to try again ({standing_rule.DECIDED}), and this session runs "
                f"unattended ({name} is set), so it is refused. No verdict was written; "
                + (f"the owner is asked instead (item {asked}), and " if asked else "")
                + f"finding {case_id} stays at its verdict for a session with the owner.")
    if not str(reason or "").strip():
        raise StageError("a verdict says why (--reason)")
    q = _q(ws)
    case = q.get(case_id)
    if case["status"] != "open":
        raise StageError(f"finding {case_id} is done ({store.ended_words(case)})")
    not_paused(case)
    tools = tools or tools_mod.StudyTools(workspace=ws)
    vpath = store.case_dir(ws, case_id) / VERDICT_FILE
    answer = case.get("answer")
    stands_alone = None
    if answer is None:
        if not case.get("studies"):
            raise StageError(f"{case_id} has no study, so no answer and no study status")
        sp = study_path(ws, case, study)
        st = _study_state(tools, sp)
        if st.get("state") not in ("pushback", "no_answer", "denied"):
            raise StageError(f"{case_id} has no final answer, and its study is "
                             f"{st.get('state')}: a verdict needs one or the other")
        stands_alone = {"study": str(sp.relative_to(ws)), "study_state": st["state"],
                        "reason": st.get("reason")}
    elif case["stage"] != "verdict":
        raise StageError(f"{case_id} is at {case['stage']}, not verdict")
    if level == "cant-tell":
        if not missing:
            raise StageError("\"can't tell from here\" names what is missing (--missing)")
        unanswered = [b for b in case.get("blind_spots") or []
                      if not b.get("answered") or b["answered"].get("choice") == "unknown"]
        if not unanswered and not (stands_alone and stands_alone["study_state"] in
                                   ("pushback", "no_answer")):
            raise StageError("\"can't tell from here\" is used only when the owner was asked "
                             "for what is missing and it went unanswered (ask first: "
                             "`ascender case ask-value`)")
    reasons = dict(reasons or {})
    side = list(case.get("side_effects_to_watch") or [])
    shared = shared_nodes(ws, (case.get("baseline") or {}).get("snapshot_id"),
                          case["pool_id"])
    for s in shared["shares"]:
        line = f"pool {s['pool_id']}, which shares {len(s['nodes'])} node(s) with this pool"
        if line not in side:
            side.append(line)
    links = list(evidence_links or [])
    if answer is not None:
        links = [answer["file"]] + [x for x in links if x != answer["file"]]
    if not (case.get("launches") or []) and "launches" not in reasons:
        if case.get("rung") == 1:
            reasons["launches"] = "rung 1: the plan needs no launch"
        elif stands_alone:
            reasons["launches"] = f"the study ended ({stands_alone['study_state']}) before " \
                                  "any launch"
    if not case.get("approvals") and "approvals" not in reasons and stands_alone:
        reasons["approvals"] = f"the study ended ({stands_alone['study_state']}) before any " \
                               "go was given"
    values = {"goal": (case.get("goal") or {}).get("goal_id"),
              "predicted_gain": case.get("predicted_gain"), "side_effects_to_watch": side,
              "approvals": case.get("approvals"), "launches": case.get("launches"),
              "conditions": dict(conditions or {}), "evidence_links": links,
              "workaround": workaround}
    empty = [k for k in LEDGER_FIELDS if values[k] in (None, [], {}, "") and k not in reasons]
    if empty:
        raise StageError("these ledger fields are empty and have no reason: "
                         + ", ".join(empty) + " (give each, or --why FIELD=REASON)")
    doc = {"schema": VERDICT_SCHEMA, "case_id": case_id, "cluster_id": case["cluster_id"],
           "pool_id": case["pool_id"], "level": level, "goes_to": LEVELS[level],
           "reason": reason, "answer": ({"file": answer["file"], "sha256": answer["sha256"]}
                                        if answer else None),
           "stands_alone": stands_alone, "missing": list(missing or []),
           "shares_with": shared, **values, "ledger_reasons": reasons,
           "rung": case.get("rung"), "written_by": by}
    text = json.dumps(doc, indent=1, sort_keys=True) + "\n"
    if vpath.is_file():
        if vpath.read_text(encoding="utf-8") == text:
            # A first run that stopped after writing the verdict (its
            # decision fact failed, say) kept no prediction yet: keep it now.
            pred = _keep_prediction(ws, case_id, level, by=by,
                                    at=(case.get("verdict") or {}).get("at"))
            return {"state": "already", "case": q.get(case_id),
                    "decision_fact": _decision_fact(ws, case_id, doc, by=by),
                    **({"prediction": pred} if level not in CLOSE_AFTER_VERDICT else {})}
        raise StageError(f"{vpath} already holds another verdict; a verdict is not rewritten")
    files.atomic_write_text(vpath, text)
    at = ledger.now_text()
    case["verdict"] = {"level": level, "reason": reason, "file": str(vpath.relative_to(ws)),
                       "sha256": _sha(vpath), "at": at, "by": by}
    case["side_effects_to_watch"] = side
    case["conditions"], case["evidence_links"] = values["conditions"], links
    case["workaround"] = workaround
    ev = _stage(ws, case, "verdict", by=by, why="verdict written")
    q.save(case)
    q.add_events(case_id, [_ev("verdict", case, who=by, source="agent", at=at,
                               key=["verdict", case["verdict"]["sha256"]],
                               detail={"level": level, "reason": reason,
                                       "stands_alone": stands_alone, "missing": doc["missing"],
                                       "file": case["verdict"]["file"]})]
                 + ([ev] if ev else []))
    out: dict[str, Any] = {"state": "written", "file": str(vpath)}
    if level not in CLOSE_AFTER_VERDICT:
        out["prediction"] = _keep_prediction(ws, case_id, level, by=by, at=at)
    out["decision_fact"] = _decision_fact(ws, case_id, doc, by=by)
    if answer is not None:
        # Under the standing rule, a step writes no inbox item; only gos and
        # truly unclear questions do (findings guide design, owner
        # 2026-11-25, "Where each check changes": apply.py's row). The
        # hand-score is neither, so with the rule covering the answer it is
        # not asked; the owner may still score by hand (`ascender case
        # hand-score ID`, after filling hand-score.md). With the rule off,
        # it is asked as before.
        rule = standing_rule.covers(ws, standing_rule.DRAFT)
        if rule.ok:
            out["hand_score_item"] = None
            out["hand_score"] = (f"not asked: under the standing rule (event "
                                 f"{rule.rule_event}), a step writes no inbox item; score "
                                 f"it by hand with `ascender case hand-score {case_id} --who "
                                 "NAME` if you want")
        else:
            out["hand_score_item"] = str(ask_hand_score(ws, case_id, by=by))
    if level in CLOSE_AFTER_VERDICT:
        case = q.get(case_id)
        out["close"] = _close(ws, case, as_=level, reason=reason, who=by, source="agent",
                              tools=tools, at=at)
    out["case"] = q.get(case_id)
    return out


def _keep_prediction(ws: Path, case_id: str, level: str, *, by: str, at: Optional[str]
                     ) -> Optional[dict[str, Any]]:
    """The finding keeps its simulator prediction, so the tick can check it
    once the change is live (#209, phase 8). Not for a verdict that closes
    the finding. Safe to run twice (prediction.keep)."""
    if level in CLOSE_AFTER_VERDICT:
        return None
    from ascender.sim import prediction
    try:
        return prediction.keep(ws, case_id, by=by, at=at)
    except (OSError, ValueError) as exc:
        return {"checkable": False, "why": f"not kept: {exc}"}


def _decision_fact(ws: Path, case_id: str, doc: Mapping[str, Any], *, by: str
                   ) -> dict[str, Any]:
    """Draft the case's `decision` fact with its conditions (Phase 8), and
    note it on the case. A draft reaches no agent until the owner approves
    it, or the standing rule does (knowledge.draft_decision asks it; then
    "item" is None and the row names the approval event, findings guide
    design, owner 2026-11-25). Safe to run twice."""
    from ascender import knowledge
    q = _q(ws)
    case = q.get(case_id)
    vsha = _sha(store.case_dir(ws, case_id) / VERDICT_FILE)
    try:
        res = knowledge.draft_decision(ws, case, doc, by=by, verdict_sha256=vsha)
    except knowledge.KnowledgeError as exc:
        raise StageError(f"the verdict is written; its decision fact is not: {exc}") from None
    row = {"path": res["path"], "item": res["item"], "sha256": res["sha256"]}
    if res.get("approved_under_rule"):
        row.update(approved_under_rule=res["approved_under_rule"],
                   source=standing_rule.SOURCE)
    if (case.get("verdict") or {}).get("decision_fact") != row:
        case["verdict"] = dict(case.get("verdict") or {}, decision_fact=row)
        q.save(case)
    return row


def remove_checkouts(ws: Path, case: dict[str, Any], *, tools: tools_mod.StudyTools, by: str
                     ) -> tuple[list[str], list[dict]]:
    """Remove each checkout that groundwork says is safe to remove (A19)."""
    notes, evs = [], []
    studies = [Path(ws) / s["path"] for s in case.get("studies") or []]
    for c in list(case.get("checkouts") or []) + list(case.get("extra_checkouts") or []):
        if c.get("removed"):
            continue
        path = Path(ws) / c["path"]
        res = tools.safe_to_remove(path, studies)
        if not res.get("safe"):
            notes.append(f"{c['path']} kept: " + "; ".join(res.get("reasons") or ["not safe"]))
            continue
        if path.exists():
            r = _git("-C", c["clone"], "worktree", "remove", str(path))
            if r.returncode != 0:
                notes.append(f"{c['path']} kept: {r.stderr.strip()}")
                continue
        c["removed"] = {"at": ledger.now_text(), "by": by}
        evs.append(_ev("checkout", case, who=by, source="agent", key=["removed", c["path"]],
                       detail={"action": "removed", "path": c["path"], "repo": c["repo"]}))
        notes.append(f"{c['path']} removed")
    return notes, evs


def _close(ws: Path, case: dict[str, Any], *, as_: str, reason: str, who: str, source: str,
           tools: tools_mod.StudyTools, at: Optional[str] = None,
           into: Optional[str] = None) -> list[str]:
    """Close the finding: its checkouts removed (when safe), the closed
    record, its cards that can never work now marked handled (issue #37,
    ended_cards.end) and settled merge cards ended. `into`: the finding
    that replaces it, named in the closed record and on the cards."""
    at = at or ledger.now_text()
    notes, evs = remove_checkouts(ws, case, tools=tools, by=who)
    closed = {"as": as_, "reason": reason, "who": who, "source": source, "at": at}
    if into:
        closed["into"] = into
    store.mark_closed(case, closed)
    q = _q(ws)
    q.save(case)
    ended = ended_cards.end(ws, case, by=f"{who} (finding closed)", at=at)
    detail: dict[str, Any] = {"as": as_, "reason": reason, "checkouts": notes}
    if ended:
        detail["ended_items"] = ended
    q.add_events(case["case_id"], evs + [_ev("closed", case, who=who, source=source, at=at,
                                             key=["closed", as_, at], detail=detail)])
    from ascender.cases import merge_offers
    merge_offers.end_settled(ws, by=f"{who} (finding closed)", at=at)
    return notes


# --------------------------------------------------------------------------- #
# Reopen: the old round is set aside, and the finding runs again
# --------------------------------------------------------------------------- #

#: What one round of the path leaves on a finding, from the plan to the work
#: item. A reopen moves each into the finding's `rounds` (kept, never
#: deleted), so the finding runs again like a new one: a new plan, run,
#: draft answer and verdict.
ROUND_FIELDS = ("draft", "answer", "verdict", "rung3", "hand_score", "action", "follow_up",
                "escalation", "untested", "prediction")
ROUND_LISTS = ("approvals", "launches")
#: A study in these states has ended (investigation/study_status.py): nothing
#: moves out of them, so a reopened finding gets a follow-up study.
STUDY_ENDED = ("answered", "pushback", "no_answer", "denied")


def set_aside_round(ws: Path, case: dict[str, Any], *, why: str, who: str, source: str,
                    at: str, tools: Optional[tools_mod.StudyTools] = None) -> list[dict]:
    """Move a reopened finding's last round out of the way, into
    case["rounds"]: its plan (its approval too), draft and final answer,
    verdict, rung 3 hand-off, hand-score, work item, approvals, launches,
    and its studies that ended. verdict.json becomes verdict-round-N.json;
    the old study folders stay. The plan goes into plan.history marked
    dropped, so the same plan bytes are refused (record_plan), as after a
    re-baseline. The round's open go cards are spent. A study that has not
    ended goes back to planning and is used again; its plan.approved.md
    becomes plan.approved-round-N.md, so the next round's go never writes
    over it. Changes `case` (the caller saves it); returns the events.
    Nothing to set aside: no event."""
    ws = Path(ws)
    cid = case["case_id"]
    plan = dict(case.get("plan") or {})
    held: dict[str, Any] = {k: case[k] for k in ROUND_FIELDS if case.get(k)}
    if plan.get("sha256"):
        held["plan"] = dict(plan)            # as it was, before its dropped entry
    held.update({k: list(case[k]) for k in ROUND_LISTS if case.get(k)})
    tools = tools or tools_mod.StudyTools(workspace=ws)
    ended, kept = [], []
    for s in case.get("studies") or []:
        st = _study_state(tools, ws / s["path"]).get("state")
        (ended if st in STUDY_ENDED else kept).append((s, st))
    if not held and not ended:
        return []
    n = len(case.get("rounds") or []) + 1
    # A study used again keeps its approved plan's copy under the round's
    # number (plan.approved-round-N.md): the next round's go writes its own.
    # A name already taken is never written over: the next free one is used
    # (free_copy_name, as for a plan sent back or re-baselined).
    copies = [(c, free_copy_name(c, f"plan.approved-round-{n}"))
              for c in (ws / s["path"] / APPROVED_COPY for s, _ in kept) if c.is_file()]
    # The round's go cards not handled yet: spent, as after a re-baseline.
    done = inbox.handled(ws)
    spent = [i for i in (plan.get("item_id"), (case.get("draft") or {}).get("item_id"),
                         (case.get("rung3") or {}).get("item_id"),
                         (case.get("rung3") or {}).get("results_item"),
                         ((case.get("verdict") or {}).get("decision_fact") or {}).get("item"))
             if i and i not in done]
    spent += [str(it["item_id"]) for it in inbox.items(ws)
              if it.get("case_id") == cid and it.get("kind") in (LAUNCH_ITEM, "hand-score")
              and inbox.status(ws, it) != "handled" and str(it["item_id"]) not in spent]
    for iid in spent:
        _supersede(ws, iid, by=f"ascender case reopen ({who})",
                   result=f"spent: the finding was reopened ({why})")
    # The verdict file: a new verdict is written beside it, never over it.
    vpath = store.case_dir(ws, cid) / VERDICT_FILE
    moved = vpath.with_name(f"verdict-round-{n}.json")
    if vpath.is_file():
        if moved.exists():
            raise StageError(f"{moved} already exists; the old verdict is not moved over it")
        vpath.replace(moved)
    if held.get("verdict") and moved.is_file():
        held["verdict"] = dict(held["verdict"], file=str(moved.relative_to(ws)),
                               moved_from=str(vpath.relative_to(ws)))
    renamed = {}
    for src, dst in copies:
        src.replace(dst)
        renamed[str(src.relative_to(ws))] = str(dst.relative_to(ws))
    ap = plan.get("approved")
    if isinstance(ap, Mapping) and ap.get("copy") in renamed:
        plan["approved"] = dict(ap, copy=renamed[ap["copy"]])
        held["plan"] = dict(held["plan"], approved=plan["approved"])
    if plan.get("sha256"):
        plan["history"] = list(plan.get("history") or []) + [{
            "sha256": plan["sha256"], "item_id": plan.get("item_id"),
            "approved": plan.get("approved"), "round": n,
            "dropped": f"reopened at {at}: {why}"}]
    case["plan"] = {"history": plan["history"]} if plan.get("history") else None
    for k in held:
        if k in ROUND_LISTS:
            case[k] = []
        elif k != "plan":
            case[k] = None
    for s, st in kept:
        if st in ("running", "draft_review"):
            tools.set_study_state(ws / s["path"], "planning", by=who,
                                  reason="the finding was reopened: plan again")
    case["studies"] = [s for s, _ in kept]
    case.setdefault("rounds", []).append(dict(
        held, round=n, set_aside_at=at, by=who, source=source, why=why,
        studies=[s for s, _ in ended], items_spent=spent))
    return [_ev("set-aside", case, who=who, source=source, at=at, key=["set-aside", n],
                detail={"round": n, "why": why, "plan_sha256": plan.get("sha256"),
                        "verdict_file": (held.get("verdict") or {}).get("file"),
                        "studies": [s["path"] for s, _ in ended], "items_spent": spent,
                        "approved_copies": sorted(renamed.values())})]


def _holds_reopened_round(q: Any, case: Mapping[str, Any]) -> bool:
    """A reopened finding back at Open or Plan that still holds its old round."""
    return store.held_round(case) and any(e.get("kind") == "reopened"
                                          for e in q.events(case["case_id"]))


def finish_reopen(ws: Path, case_id: str, *, by: str,
                  tools: Optional[tools_mod.StudyTools] = None) -> dict[str, Any]:
    """A finding reopened before reopens set the old round aside: back at
    Open or Plan with its old plan approved, or its old answer or verdict,
    still on it (store.held_round), so `ascender case plan` refused it. Set
    that round aside now (set_aside_round), and send it back to Open, so
    `ascender case open` makes the follow-up study. Records no choice of the
    owner's; any session may run it. Refused when there is nothing to set
    aside, so a second run changes nothing."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    if not _holds_reopened_round(q, case):
        raise StageError(f"{case_id} has nothing to set aside: it is not a reopened finding "
                         "that still holds its old round")
    at = ledger.now_text()
    evs = set_aside_round(ws, case, why="the reopen kept its old round; set aside later",
                          who=by, source="agent", at=at, tools=tools)
    ev = _stage(ws, case, "open", by=by, at=at,
                why="the old round is set aside; check out the code and plan again")
    q.save(case)
    q.add_events(case_id, evs + ([ev] if ev else []))
    return {"state": "set-aside", "case": case, "round": case["rounds"][-1]["round"]}


# --------------------------------------------------------------------------- #
# Escalate: a new round for a costly step (the cheap-loop plan, phase 5)
# --------------------------------------------------------------------------- #


def escalate(ws: Path, case_id: str, *, to: str, lead: Any, by: str,
             measured: Optional[Mapping[str, Any]] = None, rung3_case: Any = None,
             tools: Optional[tools_mod.StudyTools] = None) -> dict[str, Any]:
    """Leave a rung 1 study for a costly step, as a new round (ascender.
    cases.exits): `to` is spotlights, simulator or rung3. First the plan's
    scope must be as approved (check_scope), then every condition of that
    exit must hold; a refusal names each one missing, and writes nothing.

    Then the new round's request is written in the study (exits/round-N-
    TO.json), the round is set aside (set_aside_round, as a reopen does: its
    approved plan, its loop steps), the finding goes back to Plan with
    `escalation` on it ({to, rung, lead, setting | module and look_for,
    request, round, at, by}), and one `escalated` event is written. The
    leads list carries over by itself (it lives with the finding). The new
    plan must match it (record_plan): its rung, its setting, its method. A
    Spotlights round's plan always asks the owner; a rung 2 plan is approved
    under the standing rule's plan step when that is on, and its first run
    under the cost limit under the launch step (ask_launch). May run
    unattended: it approves nothing. Returns {state, to, rung, round,
    request, next, case}."""
    from ascender.cases import exits as exits_mod
    ws = Path(ws)
    if to not in exits_mod.ESCALATE_TO:
        raise StageError(f"--to is one of {', '.join(exits_mod.ESCALATE_TO)}, not {to!r}")
    q = _q(ws)
    case = q.get(case_id)
    _need(case, "run")
    words = exits_mod.EXIT_WORDS[to]
    if case.get("rung") != 1:
        raise StageError(f"escalating to {words} starts a new round from a rung 1 study; "
                         f"{case_id}'s plan is at rung {case.get('rung')}")
    busy = [str(l.get("inv_id")) for l in case.get("launches") or []
            if isinstance(l, Mapping) and l.get("state") in IN_FLIGHT]
    if busy:
        raise StageError(f"{case_id} has a launch in flight ({', '.join(busy)}); escalate "
                         "after it ends")
    started = case.get("escalation")
    if isinstance(started, Mapping) and started.get("to") == to:
        then = ("the owner sent its plan back, so this round's plan is the owner's call"
                if started.get("sent_back") else
                f"do it in this round (`ascender move-on --case {case_id}` names the step)")
        raise StageError(
            f"escalating to {words} is refused: this round was started for it (round "
            f"{started.get('round')}, lead {started.get('lead')}); {then}. Nothing was "
            "written.")
    try:
        check_scope(ws, case)
    except StageError as exc:
        raise StageError(f"escalating to {words} is refused: {exc}") from None
    tools = tools or tools_mod.StudyTools(workspace=ws)
    problems, info = exits_mod.problems_for(ws, case, to, lead, tools=tools,
                                            measured=measured, rung3_case=rung3_case)
    if problems:
        raise StageError(f"escalating to {words} is refused: " + "; ".join(problems)
                         + ". Nothing was written.")
    rows = (leads_mod.read(ws, case_id) or {}).get("leads") or []
    x = next(r for r in rows if r.get("id") == leads_mod.lead_number(lead))
    at = ledger.now_text()
    sp = study_path(ws, case, (case.get("plan") or {}).get("study"))
    why = f"escalated to {words} for lead {x['id']} ({x.get('look')})"
    evs = set_aside_round(ws, case, why=why, who=by, source="agent", at=at, tools=tools)
    n = len(case.get("rounds") or []) + 1
    request = exits_mod.write_request(ws, case, to, x, info, study=sp, round_n=n, by=by,
                                      at=at)
    rung = exits_mod.ESCALATE_TO[to]
    case["escalation"] = {
        "to": to, "rung": rung, "lead": x["id"], "look": x.get("look"), "round": n,
        "request": request, "at": at, "by": by,
        **{k: info[k] for k in ("setting", "module", "look_for") if info.get(k)},
        **({"sim_check": info["sim_check"]} if info.get("sim_check") else {}),
        **({"measured": info["measured"]} if info.get("measured") else {}),
        "leads_version": (leads_mod.read(ws, case_id) or {}).get("version")}
    ev = _ev("escalated", case, who=by, source="agent", at=at,
             key=[exits_mod.ESCALATED_EVENT, n, to, x["id"]],
             detail=dict(case["escalation"], why=why))
    st = _stage(ws, case, "plan", by=by, at=at,
                why=f"a new round at rung {rung}: {why}")
    q.save(case)
    q.add_events(case_id, evs + [ev] + ([st] if st else []))
    return {"state": "escalated", "to": to, "rung": rung, "round": n, "request": request,
            "next": exits_mod.next_text(case_id, to), "case": case}


# --------------------------------------------------------------------------- #
# Hand-score
# --------------------------------------------------------------------------- #

HAND_SCORE_ROWS = ("question", "grounding", "baseline", "apparatus", "guards", "claims",
                   "evidence", "repro", "negatives", "caveats", "method_plan")


def ask_hand_score(ws: Path, case_id: str, *, by: str) -> Path:
    case = _q(ws).get(case_id)
    sp = Path(ws) / (case.get("answer") or {}).get("study", case["studies"][0]["path"])
    hs = sp / "hand-score.md"
    path, _ = inbox.write_item(
        ws, day=ledger.now_text()[:10], kind="hand-score", key=[case_id, "hand-score"],
        title="Hand-score its answer",
        body=(f"Score the study's answer on the eleven rows ({', '.join(HAND_SCORE_ROWS)}) "
              f"in its table, `{hs.relative_to(ws)}`: 0, 1 or 2 each, or N/A with a reason, "
              "and a one-line note per row. A blank row is never counted as 0. Then answer "
              "`choice: scored` with your name; the total is stored with the finding."),
        choices=[{"choice": "scored", "means": "I filled the table in hand-score.md"}],
        cluster_id=case["cluster_id"], pool_id=case["pool_id"], case_id=case_id,
        created_by=f"ascender case ({by})")
    return path


def record_hand_score(ws: Path, case_id: str, *, who: str, source: str,
                      item: Optional[str] = None, tools: Optional[tools_mod.StudyTools] = None,
                      environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    _human(source, who, "a hand-score", environ)
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    sp = ws / ((case.get("answer") or {}).get("study") or case["studies"][0]["path"])
    tools.hand_score(sp, by=who)
    doc = json.loads((sp / "hand-score.json").read_text(encoding="utf-8"))
    case["hand_score"] = {"total": doc["total"], "max": doc["max"], "n_na": doc.get("n_na"),
                          "by": who, "source": source, "at": doc.get("at"), "item_id": item,
                          "file": str((sp / "hand-score.json").relative_to(ws))}
    q.save(case)
    q.add_events(case_id, [_ev("hand-score", case, who=who, source=source,
                               key=["hand-score", doc["total"], doc["max"], who],
                               detail={"total": doc["total"], "max": doc["max"],
                                       "n_na": doc.get("n_na"), "item_id": item})])
    return case
