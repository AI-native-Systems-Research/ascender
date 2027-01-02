"""`ascender report`: the design's nine metrics, from the event logs
(design, "Metrics to record"; plan, "Later").

It reads, and never writes:

    cases/<case-id>/events.jsonl   the case event log: every change to a case
                                   and every human choice on it
    events.jsonl                   the workspace event log: events that belong
                                   to no case (rule and fact approvals, an
                                   owner's confirm of a pool's EPP)
    cases/<case-id>/case.json      for the fields a later stage writes into
                                   the case record (predicted and measured
                                   gain, launches, hand-score)
    signals/ticks.jsonl            only to say which days the loop has seen

A metric whose data is not recorded yet says "not recorded yet" and why.
It is never printed as 0. A count is printed only when the events that
make it are recorded, and then it says since when.

The event kinds each metric counts are in METRICS below. Phase 3 writes
some of them today (opened, attached, repeat, merged, duplicate, split,
closed, reopened). The rest are the names later phases write.

These names are official (decision Q32, Nov 23): Phases 4, 6 and 8 use
them as they are. Every event kind any code writes is in EVENT_KINDS (the
metrics' kinds plus OTHER_EVENTS), and a test fails when code writes a kind
that is not.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ascender import ledger

NOT_YET = "not recorded yet"
#: (metric id, the question it answers, the event kinds it counts, who writes them)
METRICS = (
    ("plans", "Plans approved, edited, reworked, denied: are the plans sensible?",
     ("plan-approved", "plan-edited", "plan-reworked", "plan-denied"),
     "Phase 4's plan review"),
    ("proposals", "Proposals approved vs rejected: are the verdicts useful?",
     ("action-approved", "action-rejected"), "Phase 6's actions"),
    ("sim2real", "Predicted gain vs sim2real gain: can we trust the simulator?",
     (), "Phase 4 (predicted gain, at Plan) and Phase 7 (sim2real results)"),
    ("production", "Predicted gain vs production gain: did the change really help?",
     (), "Phase 4 (predicted gain, at Plan) and Phase 6 (follow-up)"),
    ("reopened", "\"Nothing to do\" verdicts later reopened: is the loop missing things?",
     ("closed", "verdict", "reopened"),
     "Phase 3 (the owner's close and reopen) and Phase 5 (a change that reopens a finding)"),
    ("grouping", "Findings merged, split, or marked duplicate: is grouping working?",
     ("opened", "merged", "split", "duplicate"), "Phase 3 (grouping and the owner's choices)"),
    ("learning", "Draft rules and facts approved: is the loop learning?",
     ("rule-drafted", "rule-approved", "fact-drafted", "fact-approved"),
     "Phase 8 (rules and knowledge)"),
    ("cost", "Cost and time per finding, by rung: what does an answer cost?",
     ("launch",), "Phase 4 (each launch)"),
    ("hand-score", "Hand-score from the investigation skill: is the answer good quality?",
     ("hand-score",), "Phase 4 (the hand-score inbox item)"),
)


#: Official event kinds that no metric counts: (kind, what it records, who writes it).
OTHER_EVENTS = (
    ("attached", "a flag joined to a finding in progress", "Phase 3 (the tick and grouping)"),
    ("repeat", "a flag seen again on a done finding", "Phase 3 (the tick)"),
    ("change-watch", "a change named something a done finding depends on: it is watched, "
     "and reopened only if its flags move", "Phase 5 (ascender.changes.watch)"),
    ("change-watch-ended", "nothing moved after the change: the done finding stays done",
     "Phase 5 (ascender.changes.watch)"),
    ("change-seen", "a change touched a done finding only weakly: a note, nothing asked",
     "Phase 5 (ascender.changes.watch)"),
    ("question", "a typed question added to a finding in progress", "Phase 3 (`ascender ask`)"),
    ("goal-named", "the owner chose a finding's main goal from its pool's goals, or handed "
     "it back to the order of goals (--auto)", "`ascender case goal`"),
    ("goal-changed", "a finding's main goal changed, worked out again from its flags' goals "
     "(ascender.cases.main_goal)", "the tick, `ascender group apply`, a merge or a split"),
    ("set-aside", "a reopened finding's old round (plan, answer, verdict) moved into its "
     "rounds, so it runs again", "`ascender case reopen` or `ascender case finish-reopen`"),
    ("inbox-answered", "the owner answered an inbox item live, in chat or on the "
     "page, and Ascender acted on it", "`ascender inbox answer` or `ascender ui`"),
    ("due-noted", "a due follow-up written to the inbox", "Phase 3 (the tick)"),
    ("epp-confirmed", "the owner confirmed a pool's new active EPP",
     "Phase 5 (`ascender pool confirm-epp`)"),
    ("change-answered", "the owner's answer to a change item (an EPP rollout, a re-check, "
     "a metric or pool change) was acted on",
     "`ascender inbox apply` or `ascender inbox answer` (ascender.cases.change_answers)"),
    ("note", "a note on a finding in progress, no change of state",
     "the owner, or an agent on the owner's word (decision R19)"),
    # Phase 4: running a case.
    ("stage", "a finding moved to its next stage (or back, after a rework)",
     "Phase 4 (each stage step)"),
    ("checkout", "a code checkout made at the pool's commit, or removed when safe",
     "Phase 4 (Open, Close)"),
    ("fetched", "a commit a clone lacked fetched from the clone's origin, objects only "
     "(nothing else in the clone changes)",
     "Phase 4 (Open) and Phase 5 (`ascender changes code-review`)"),
    ("cloned", "Ascender's own bare clone of a repo made, from the url repos.yaml gives, in "
     "its clones folder", "Phase 4 (Open) and Phase 5 (`ascender changes code-review`)"),
    ("study", "the finding's study made in its folder", "Phase 4 (Open)"),
    ("floor-run", "the floor's checks ran on saved data before the plan: when it started, "
     "which servers, what changed (cases/<id>/floor.json)", "`ascender case floor`"),
    ("check-run", "a toolbox check ran on saved data for a study, as a file it can cite "
     "(<study>/checks/)", "`ascender case check`"),
    ("blind-spot", "the owner asked for a value the finding needs (not collected, or inferred)",
     "Phase 4 (Open, or any step)"),
    ("try-again-choice", "the owner's answer at a \"can't tell\" verdict: try again (the "
     "round set aside) or end it (supply is a fact-supplied event)",
     "Phase 4 (the try-again inbox item, or `ascender case try-again`)"),
    ("fact-supplied", "the owner's answer to a blind spot: a dated value, or \"unknown\"",
     "Phase 4 (chat or the inbox)"),
    ("plan-drafted", "a plan's ledger fields recorded and its go put in the inbox",
     "Phase 4 (Plan)"),
    ("go-used", "a go that is not a launch was used, once (its row in the study's runtime "
                "database decides; the event is history)",
     "Phase 4 (plan review, draft answer)"),
    ("launch-approved", "the owner's launch go, copied from the runtime",
     "Phase 4 (after every launch step)"),
    ("draft-approved", "the owner's go on the draft answer, with its review record",
     "Phase 4 (Draft answer)"),
    ("draft-returned", "the owner sent the draft answer back", "Phase 4 (Draft answer)"),
    # Phase 5: staleness of open cases.
    ("paused-stale", "a finding in progress paused at its next step: a change may have made its "
     "evidence stale", "Phase 5 (the change check, every tick)"),
    ("stale-choice", "the owner's choice on a paused finding: close as resolved, re-baseline, "
     "keep going, or (from verdict on) end it for a new finding (keep going may be "
     "Ascender's, under the standing rule)",
     "Phase 5 (chat or the inbox; `ascender case stale-recommend`)"),
    ("stale-recommended", "Ascender's recommendation on a paused finding, after looking at the "
     "change and the finding's flags on the newest day", "`ascender case stale-recommend`"),
    ("recheck-recommended", "Ascender's suggestion on the change re-check of a finding a "
     "change reopened, saved as a choice (it chooses nothing)",
     "`ascender case recheck-recommend`"),
    ("re-baselined", "a finding's evidence frozen again on a newer snapshot (the old baseline "
     "kept in its history)", "Phase 5 (the owner's re-baseline choice)"),
    # Phase 5: the code-diff review of a new llm-d or vLLM version.
    ("code-review-drafted", "the agent's review of a new llm-d or vLLM version put in the "
     "inbox as a draft", "Phase 5 (`ascender changes code-review --post`)"),
    ("code-review-skipped", "the owner chose to skip the review of a new llm-d or vLLM version",
     "Phase 5 (the owner, through the review's inbox item)"),
    ("code-review-answered", "the owner's answer to a code-diff review: noted on the findings it "
     "names, a finding to start, or ignored", "Phase 6 (`ascender inbox apply`)"),
    # Phase 6: actions out and follow-up.
    ("action-drafted", "the hand-off, issue or question drafted, and its question or go "
     "card put in the inbox", "Phase 6 (`ascender case action`)"),
    ("filed", "an issue or question filed on GitHub after the owner's go, or found filed "
     "before by its fingerprint marker", "Phase 6 (`ascender case file`)"),
    ("filing-failed", "filing was tried after the owner's go and failed; nothing was filed",
     "Phase 6 (`ascender case file`)"),
    ("shipped", "the owner said the hand-off's change shipped, and on which day",
     "Phase 6 (chat or the inbox)"),
    ("follow-up", "the follow-up's predicted vs measured gain and side effects, or the "
     "owner's judge of them", "Phase 6 (the tick, chat or the inbox)"),
    # Phase 7: the rung 3 hand-off.
    ("rung3-handoff", "a config-only finding passed groundwork's evidence check, its hand-off "
     "was written, and its own rung 3 go was put in the inbox", "Phase 7 (`ascender case "
     "rung3`)"),
    ("rung3-approved", "the owner's rung 3 go: who, when, the cost approved, and that the "
     "owner sets up the test cluster", "Phase 7 (chat or the inbox)"),
    ("rung3-declined", "the owner said no to the rung 3 hand-off", "Phase 7 (chat or the "
     "inbox)"),
    # Phase 8: learning.
    ("fact-rejected", "the owner rejected a draft fact; it is set to deprecated and reaches "
     "no agent", "Phase 8 (chat or the inbox)"),
    ("rule-rejected", "the owner rejected a draft rule; nothing is installed",
     "Phase 8 (chat or the inbox)"),
    ("rule-promotion-drafted", "a cluster rule proposed for the generic library, with its "
     "evidence, put in the inbox", "Phase 8 (`ascender rules promote`)"),
    ("rule-promoted", "the owner approved a rule for the generic library; it is written "
     "under rules/generic/promoted/", "Phase 8 (chat or the inbox)"),
    ("rule-promotion-declined", "the owner said no to a rule for the generic library",
     "Phase 8 (chat or the inbox)"),
    ("sweep-prepared", "the open-ended sweep's material written for an agent",
     "Phase 8 (`ascender rules sweep prepare`)"),
    ("sweep-checked", "the sweep's output checked: draft rules and draft facts only",
     "Phase 8 (`ascender rules sweep finish`)"),
    ("rule-change-drafted", "a change to one rule's fit for one pool (on, off, levels) "
     "drafted, tried on the stored days, and put in the inbox",
     "`ascender rules change draft`"),
    ("rule-fit-changed", "the owner changed one rule's fit for one pool in rules/fitted.yaml, "
     "with the file's sha256 before and after (or recorded a change made by hand earlier)",
     "`ascender rules change approve` or `record` (chat or the inbox)"),
    ("rule-change-rejected", "the owner said no to a rule change; no file changed",
     "`ascender rules change reject` (chat or the inbox)"),
    ("rule-change-superseded", "an older change draft for the same pool and rule that could "
     "no longer be approved, marked replaced by a newer draft; its inbox card is closed",
     "`ascender rules change draft` or `approve`"),
    ("cluster-change-drafted", "a change to cluster.yaml drafted beside the file (a proposed "
     "file, its diff and what it widens) and put in the inbox as a go card; no file changed",
     "`ascender cluster change draft`, or a declare, retire or fix pool-change answer"),
    ("cluster-yaml-changed", "the owner's go changed cluster.yaml: who, their words, and the "
     "file's sha256 before and after (the old file kept as a dated copy)",
     "`ascender cluster change approve`, or the go card answered (chat, the page or the inbox)"),
    ("cluster-change-rejected", "the owner said no to a cluster.yaml change; no file changed",
     "`ascender cluster change reject`, or `no` on the go card"),
    ("day-left-out-fetched", "with the owner's go, a recorded day got the questions and raw "
     "metrics its list left out because cluster.yaml was wrong then (new reads on a past day, "
     "A6): who, the cluster.yaml sha256, what was added, the requests sent",
     "the owner (`ascender record left-out --confirm --who`, attended only)"),
    ("rule-noted", "a session left a note that a rule looks wrong for a pool, for the sweep",
     "`ascender rules note add` (any session)"),
    ("rule-note-closed", "a rule note closed, with why, and the draft it became if any",
     "`ascender rules note close` (the sweep, or any session)"),
    ("cluster-change-picked-up", "a detected cluster change (a pool change or an EPP rollout) "
     "applied to cluster.yaml by Ascender under the standing rule's `cluster-change` step",
     "`ascender cluster pick-up` (the tick, under the standing rule)"),
    ("fitted-adopted", "an onboarding or refit draft's pool entry put into rules/fitted.yaml, "
     "keeping the owner's own choices, with the file's sha256 before and after",
     "`ascender inbox answer` with `approve` on a refit item (chat, the page or the inbox), "
     "or `ascender rules adopt approve` for a pool's first fit (chat)"),
    # First-time setup.
    ("cluster-yaml-created", "the owner's yes wrote the workspace's first cluster.yaml from "
     "a draft read off the cluster: who, their words and the file's sha256",
     "`ascender cluster discover approve` (chat)"),
    ("bootstrap-files-written", "the owner's yes wrote setup step D's small files "
     "(recording.yaml, repos.yaml, collect.yaml) from a draft: who, their words, which files "
     "were written and which were there already", "`ascender bootstrap files approve` (chat)"),
    ("bootstrap-guard-written", "the owner's yes added the guard rules to the agent host's "
     "file in the workspace (only added, nothing removed): who, their words, the host, the "
     "rules added and the rules left to the owner", "`ascender bootstrap guard --write` (chat)"),
    ("bootstrap-guard-set-up", "the owner's word that they set up the guard rules Ascender "
     "can't write for their agent host (Ascender can't check those): who, their words, the "
     "host and the rules", "`ascender bootstrap guard --owner-set-up` (chat)"),
    ("bootstrap-baselines-written", "the owner's yes wrote each new pool's first baselines "
     "file, which says it has none yet: who, their words and the pools",
     "`ascender bootstrap baselines approve` (chat)"),
    ("snapshot-day-redone", "a day's snapshot folder was moved aside and the day recorded "
     "afresh", "issue #417 (ascender.snapshot.redo)"),
    ("recording-start-changed", "a person moved the recording start, and the verdict chain "
     "with it when needed", "issue #416 (ascender.recorder.start)"),
    ("bootstrap-note-added", "the agent wrote down a setup step it did outside "
     "Ascender's commands; detail: the note's ID and text", "`ascender bootstrap note add`"),
    ("bootstrap-note-closed", "the agent closed a setup note: it is no longer in force; "
     "detail: the note's ID and why", "`ascender bootstrap note close`"),
    ("bootstrap-cost-written", "the owner's yes put a pool's drafted cost model in use as "
     "cost-models/<pool>.yaml, with the values they gave: who, their words, the draft, the "
     "values given and the ones still empty", "`ascender bootstrap cost approve` (chat)"),
    ("objective-drafted", "the agent wrote objective.yaml as a draft from the owner's "
     "interview answers; detail: the pools, and the file's sha256 before and after",
     "`ascender objective draft`"),
    ("cost-price-key-changed", "the tick gave one cost model's GPU-hour price key its new "
     "name, with its value kept; detail: the file, and its sha256 before and after",
     "`ascender tick` (ascender.rules.costkey)"),
    ("objective-confirmed", "the owner's yes set objective.yaml's status to confirmed, after "
     "`ascender objective check` passed: who, their words, and the file's sha256 before and "
     "after", "`ascender objective confirm --digest` (chat)"),
    ("objective-change-drafted", "a change to confirmed goals drafted beside objective.yaml "
     "(the proposed file, its diff, the old and new side by side, each saved day's result)",
     "`ascender objective change draft`"),
    ("objective-changed", "the owner's yes changed confirmed goals in objective.yaml: who, "
     "their words, and the file's sha256 before and after (the old file kept as a dated copy)",
     "`ascender objective change approve` (chat)"),
    ("objective-change-rejected", "the owner said no to a change of objective.yaml; no file "
     "changed", "`ascender objective change reject` (chat)"),
    # Setup's fast path: two yeses instead of about ten (owner, 2026-12-15).
    ("fast-reads", "the owner's yes to the fast path's read-only reads, listed in full: "
     "the cluster, the workspace folder, the token file, the reads and how long the yes "
     "lasts", "`ascender bootstrap fast start --digest` (chat)"),
    ("fast-approved", "the owner's yes to the fast path's whole bundle: the code, their "
     "words, and every part with its sha256, each written through today's writers",
     "`ascender bootstrap fast approve --digest` (chat)"),
    ("pool-overlap-kept", "the owner's word, with their name, to keep InferencePools that "
     "select the same servers as separate pools, for that exact set: the daily check then "
     "writes no card for it", "`ascender bootstrap fast approve`, from the draft's "
     "`--overlap SET=keep` (chat)"),
    # Findings that are stuck or wait for data (owner, 2026-12-04).
    ("step-stopped", "a finding's step was refused, or ran and changed nothing: the "
     "finding is held as stuck until something it depends on changes",
     "the `ascender case` step commands (ascender.cases.holds)"),
    ("waits-for-data", "a finding held until the days it needs are saved",
     "`ascender case wait-for`"),
    ("wait-for-data-ended", "a finding's wait for data ended by hand, before its days were "
     "saved", "`ascender case wait-for --clear`"),
    # Setup fixes and free reads (cheap-step rules, phase 1).
    ("waits-for-setup", "a finding held until a setup fix is made (a metrics key, a tool or "
     "a login this machine lacks); one setup item tells the owner", "`ascender case ask-setup`"),
    ("setup-fixed", "the preflight says the ability a finding waited for is ready, so its "
     "wait ended and it goes on", "`ascender preflight`, or the owner's `fixed` answer"),
    ("setup-wait-ended", "a finding's wait for a setup fix ended without the fix: ended by "
     "hand, or the finding moved to another stage", "`ascender case ask-setup --clear`, or "
     "`ascender preflight`"),
    ("setup-said-fixed", "the owner said a setup fix is made while the preflight still "
     "said not ready; their `fixed` is kept, so the finding goes on once a later preflight "
     "says ready", "the owner's `fixed` answer"),
    # The leads list (the cheap-loop plan, phase 3).
    ("leads-updated", "a new version of the finding's leads list (where to look, and how "
     "each lead stands), checked against the last one (cases/<id>/leads.json)",
     "`ascender case leads --file`"),
    ("loop-step", "one step of the cheap loop in a rung 1 study: the lead it ran, how many "
     "new facts it cited, and the plan's step log entry it added (case.json `loop`)",
     "`ascender case leads --file` with \"ran\""),
    ("leads-owner", "the owner pinned a lead to the top, vetoed one, or cleared it",
     "`ascender case leads --pin/--veto/--clear`, or the owner's note"),
    # The study's exits (the cheap-loop plan, phase 5).
    ("escalated", "a rung 1 study left for a costly step as a new round: a Spotlights "
     "search, a simulator run or a rung 3 hand-off; the round was set aside and the "
     "finding went back to plan, carrying its leads", "`ascender case escalate`"),
    ("idea-untested", "the simulator can't model a lead's setting and there is no rung 3 "
     "hand-off, so the answer names the idea as untested, with the reason",
     "`ascender case untested`"),
    ("extra-checkout", "a second checkout of a repo at another commit, for the same finding "
     "(a free read, never asked)", "`ascender case checkout`"),
    ("rung3-imported", "results from the owner's test cluster imported as a linked study, "
     "and the sim2real gain measured", "Phase 7 (`ascender case rung3-import`)"),
    ("rung3-abandoned", "the owner said no results will come; the finding moves on without "
     "them", "Phase 7 (chat or the inbox)"),
    # The standing rule (findings guide design, owner 2026-11-25).
    ("standing-rule-on", "the owner turned the standing rule on: Ascender approves the steps "
     "on its list itself (each approval names this event)",
     "the owner (`ascender standing-rule on`, attended only)"),
    ("standing-rule-off", "the owner turned the standing rule off: every step asks again, "
     "as before the rule", "the owner (`ascender standing-rule off`, attended only)"),
    # Early baselines and the traffic check.
    ("baselines-adopted", "a pool's new baselines put in use: what changed, what was kept, "
     "and the backup of the old file", "`ascender rules baselines-refresh` or the owner's yes"),
    ("checks-changed", "the checks that open findings changed (rules/watch-only.yaml "
     "turned_on): which went on or off, who chose, the backup of the old file",
     "the owner's answer to the checks question (ascender.checks_review)"),
    ("so-far-captured", "a capture of the day so far saved, after the owner's yes: who, "
     "their words, the hours read", "`ascender record so-far` (chat)"),
    ("epps-measured-widened", "the first day the traffic check measured every EPP of a pool "
     "that had traffic", "the change check (ascender.changes.run)"),
    # Issue #209, phase 8: the simulator's prediction, checked after a real change.
    ("prediction-kept", "at the verdict, the finding kept its simulator run's prediction: the "
     "setting, the value and each goal's expected change", "the verdict "
     "(ascender.sim.prediction)"),
    ("prediction-checked", "the prediction checked against the days after the change went "
     "live: compared, changed to another value, or not seen", "the tick "
     "(ascender.sim.prediction)"),
    # Issue #209, phase 9: the owner's yes to a new BLIS release after the recheck.
    ("blis-move-approved", "the owner said yes to the new BLIS binary after seeing the "
     "recheck summary: who, their words, the summary's short code", "`ascender sim recheck "
     "--approve` (chat)"),
)
#: Every official event kind.
EVENT_KINDS = tuple(sorted({k for _m, _q, kinds, _w in METRICS for k in kinds}
                           | {k for k, _what, _who in OTHER_EVENTS}))


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #


def read_logs(ws: Path) -> dict[str, Any]:
    ws = Path(ws)
    cases_dir = ws / "cases"
    case_events: list[dict[str, Any]] = []
    cases: dict[str, dict[str, Any]] = {}
    logs = 0
    for d in sorted(cases_dir.iterdir()) if cases_dir.is_dir() else []:
        if not d.is_dir():
            continue
        p = d / "events.jsonl"
        if p.is_file():
            logs += 1
            case_events += ledger.read(p)
        c = d / "case.json"
        if c.is_file():
            cases[d.name] = json.loads(c.read_text(encoding="utf-8"))
    wp = ledger.workspace_events(ws)
    ws_events = ledger.read(wp) if wp.is_file() else []
    ticks = []
    tp = ws / "signals" / "ticks.jsonl"
    if tp.is_file():
        ticks = [json.loads(l) for l in tp.read_text(encoding="utf-8").splitlines() if l.strip()]
    return {"case_events": sorted(case_events, key=lambda e: (e.get("at") or "", e["event_id"])),
            "workspace_events": ws_events, "workspace_log": wp.is_file(), "case_logs": logs,
            "cases": cases, "ticks": ticks}


def _of(events: list[Mapping[str, Any]], kinds: tuple[str, ...]) -> list[Mapping[str, Any]]:
    return [e for e in events if e.get("kind") in kinds]


def _since(events: list[Mapping[str, Any]]) -> Optional[str]:
    days = sorted(str(e.get("at") or "")[:10] for e in events if e.get("at"))
    return days[0] if days else None


def _not_yet(why: str) -> dict[str, Any]:
    return {"status": NOT_YET, "why": why}


# --------------------------------------------------------------------------- #
# The nine metrics
# --------------------------------------------------------------------------- #


def _counted(kinds: tuple[str, ...], events: list, writer: str) -> dict[str, Any]:
    got = _of(events, kinds)
    if not got:
        return _not_yet(f"no event of kind {', '.join(kinds)} is in the logs; {writer} "
                        "will write them")
    c = Counter(e["kind"] for e in got)
    return {"status": "recorded", "since": _since(got),
            "counts": {k: c.get(k, 0) for k in kinds},
            "lines": [f"{k}: {c.get(k, 0)}" for k in kinds]}


def _gains(cases: Mapping[str, Mapping[str, Any]], measured: str, writer: str
           ) -> dict[str, Any]:
    pairs, predicted_only = [], 0
    for cid, c in sorted(cases.items()):
        pred = c.get("predicted_gain")
        got = (c.get("measured_gain") or {}).get(measured)
        if pred is not None and got is not None:
            pairs.append({"case_id": cid, "predicted": pred, "measured": got})
        elif pred is not None:
            predicted_only += 1
    if not pairs:
        why = (f"no finding has both a predicted gain and a {measured} gain; {writer} will "
               "write them"
               + (f" ({predicted_only} finding(s) have a predicted gain only)" if predicted_only
                  else ""))
        return _not_yet(why)
    return {"status": "recorded", "pairs": pairs,
            "lines": [f"{p['case_id']}: predicted {json.dumps(p['predicted'])}, "
                      f"{measured} {json.dumps(p['measured'])}" for p in pairs]}


def _reopened(events: list[Mapping[str, Any]], has_logs: bool) -> dict[str, Any]:
    if not has_logs:
        return _not_yet("no finding's event log yet")
    closes: dict[str, list[Mapping[str, Any]]] = {}
    seen: set[tuple[Any, ...]] = set()
    for e in events:
        how = (e.get("detail") or {}).get("as") if e.get("kind") == "closed" else \
            (e.get("detail") or {}).get("level") if e.get("kind") == "verdict" else None
        if how in ("nothing-to-do", "cant-tell"):
            # A verdict at this level closes the finding at the same moment:
            # its `verdict` and `closed` events are one close, counted once.
            mark = (how, e.get("case_id"), e.get("at"))
            if mark in seen:
                continue
            seen.add(mark)
            closes.setdefault(how, []).append(e)
    if not closes:
        return {"status": "none yet", "since": _since(events),
                "lines": ["no finding has been closed as \"nothing to do\" or \"can't tell\" yet, "
                          "so none could be reopened (not a rate of 0)"]}
    lines, out = [], {}
    for how in ("nothing-to-do", "cant-tell"):
        cl = closes.get(how) or []
        if not cl:
            lines.append(f"{how}: no finding closed this way yet")
            continue
        again = []
        for e in cl:
            later = [r for r in events if r.get("kind") == "reopened"
                     and r.get("case_id") == e.get("case_id") and (r.get("at") or "") >
                     (e.get("at") or "")]
            if later:
                again.append({"case_id": e.get("case_id"), "reopened_by": later[0].get("who"),
                              "source": later[0].get("source")})
        out[how] = {"closed": len(cl), "reopened": len(again), "cases": again}
        lines.append(f"{how}: {len(cl)} closed, {len(again)} later reopened"
                     + (": " + ", ".join(f"{a['case_id']} (by {a['reopened_by']}, "
                                         f"{a['source']})" for a in again) if again else ""))
    return {"status": "recorded", "since": _since(events), "closes": out, "lines": lines}


def _grouping(events: list[Mapping[str, Any]], has_logs: bool) -> dict[str, Any]:
    if not has_logs:
        return _not_yet("no finding's event log yet")
    opened = [e for e in events if e.get("kind") == "opened"]
    # merge, duplicate and split each write an event in both cases; count
    # the one in the case the signals left (its detail has "into")
    one = {k: [e for e in events if e.get("kind") == k and (e.get("detail") or {}).get("into")]
           for k in ("merged", "duplicate", "split")}
    by = Counter(e.get("source") for e in opened)
    lines = [f"findings started: {len(opened)} ("
             + ", ".join(f"{n} by {s}" for s, n in sorted(by.items())) + ")"]
    lines += [f"{k}: {len(v)}" for k, v in one.items()]
    att = Counter(e.get("source") for e in events if e.get("kind") == "attached")
    rep = sum(1 for e in events if e.get("kind") == "repeat")
    lines.append(f"flags joined to a finding in progress: {sum(att.values())}"
                 + (" (" + ", ".join(f"{n} by {s}" for s, n in sorted(att.items())) + ")"
                    if att else "") + f"; repeats of a done finding: {rep}")
    return {"status": "recorded", "since": _since(events), "opened": len(opened),
            "counts": {k: len(v) for k, v in one.items()}, "lines": lines}


def _cost(events: list[Mapping[str, Any]], cases: Mapping[str, Mapping[str, Any]],
          writer: str) -> dict[str, Any]:
    launches = [dict(l, case_id=cid) for cid, c in sorted(cases.items())
                for l in c.get("launches") or []]
    # A launch is in its case record and in a `launch` event: count it once.
    known = {l.get("inv_id") for l in launches if l.get("inv_id")}
    launches += [dict(e.get("detail") or {}, case_id=e.get("case_id"))
                 for e in _of(events, ("launch",))
                 if not (e.get("detail") or {}).get("inv_id") in known]
    if not launches:
        return _not_yet(f"no launch is recorded in any finding or event; {writer} will record them "
                        "(the runtime records no cost today, so cost will be the plan's "
                        "estimate, marked \"not measured\")")
    by: dict[str, dict[str, Any]] = {}
    for l in launches:
        r = by.setdefault(str(l.get("rung", "rung not recorded")), {"launches": 0, "cases": set(),
                                                                    "seconds": [], "cost": []})
        r["launches"] += 1
        r["cases"].add(l.get("case_id"))
        if l.get("seconds") is not None:
            r["seconds"].append(l["seconds"])
        if l.get("cost") is not None:
            r["cost"].append(l["cost"])
    lines = [f"rung {k}: {v['launches']} launch(es) in {len(v['cases'])} finding(s); time "
             + (f"{len(v['seconds'])} recorded" if v["seconds"] else "not recorded")
             + "; cost " + (f"{len(v['cost'])} recorded" if v["cost"] else "not recorded")
             for k, v in sorted(by.items())]
    return {"status": "recorded", "lines": lines}


def _hand_score(events: list[Mapping[str, Any]], cases: Mapping[str, Mapping[str, Any]],
                writer: str) -> dict[str, Any]:
    scores = {cid: c["hand_score"] for cid, c in sorted(cases.items())
              if c.get("hand_score") is not None}
    for e in _of(events, ("hand-score",)):
        scores.setdefault(str(e.get("case_id")), (e.get("detail") or {}).get("total"))
    if not scores:
        return _not_yet(f"no finding has a hand-score; {writer} will store it")
    return {"status": "recorded", "scores": scores,
            "lines": [f"{cid}: {json.dumps(s)}" for cid, s in scores.items()]}


def build(ws: Path) -> dict[str, Any]:
    logs = read_logs(ws)
    ce, we, cases = logs["case_events"], logs["workspace_events"], logs["cases"]
    has = logs["case_logs"] > 0
    out: dict[str, Any] = {}
    for mid, question, kinds, writer in METRICS:
        if mid == "plans" or mid == "proposals":
            r = _counted(kinds, ce, writer)
        elif mid == "sim2real":
            r = _gains(cases, "sim2real", writer)
        elif mid == "production":
            r = _gains(cases, "production", writer)
        elif mid == "reopened":
            r = _reopened(ce, has)
        elif mid == "grouping":
            r = _grouping(ce, has)
        elif mid == "learning":
            r = _counted(kinds, we, writer)
        elif mid == "cost":
            r = _cost(ce, cases, writer)
        else:
            r = _hand_score(ce, cases, writer)
        out[mid] = dict(r, question=question)
    days = sorted(t.get("snapshot_id") for t in logs["ticks"] if t.get("snapshot_id"))
    return {"sources": {"case_logs": logs["case_logs"], "case_events": len(ce),
                        "workspace_log": logs["workspace_log"], "workspace_events": len(we),
                        "cases": len(cases), "days_ticked": len(days),
                        "first_day": days[0] if days else None,
                        "last_day": days[-1] if days else None},
            "metrics": out}


def lines(doc: Mapping[str, Any]) -> list[str]:
    s = doc["sources"]
    out = [f"Read {s['case_events']} event(s) from {s['case_logs']} finding log(s) and "
           + (f"{s['workspace_events']} from the workspace log" if s["workspace_log"]
              else "no workspace log (events.jsonl is not there yet)")
           + (f"; the loop has ticked {s['days_ticked']} day(s), {s['first_day']} to "
              f"{s['last_day']}." if s["days_ticked"] else "; no day ticked yet."), ""]
    for i, (mid, *_rest) in enumerate(METRICS, 1):
        m = doc["metrics"][mid]
        out.append(f"{i}. {m['question']}")
        if m["status"] == NOT_YET:
            out.append(f"   {NOT_YET}: {m['why']}.")
        else:
            if m.get("since"):
                out.append(f"   (events since {m['since']})")
            out += [f"   {l}" for l in m.get("lines") or []]
        out.append("")
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    doc = build(Path(os.path.expanduser(args.workspace)))
    if args.json:
        out(json.dumps(doc, indent=1, sort_keys=True, default=sorted))
    else:
        for l in lines(doc):
            out(l)
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("report", help="the design's nine metrics, from the event logs "
                                      "(read-only)")
    p.add_argument("--workspace", default=None)
    p.add_argument("--json", action="store_true", help="print the numbers as JSON")
    p.set_defaults(func=_cmd)
