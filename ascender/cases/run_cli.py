"""CLI for running a case (plan Phase 4). What it prints says "finding",
"in progress", "done", "waiting on you" and "flag" (findings guide design,
owner 2026-11-25, "Words"); the commands, flags and JSON keep their names.

    ascender case open ID [--component C]          checkout + study (may wait on a blind spot)
    ascender case plan ID [--study S]              record plan.md's ledger fields; its go to the inbox
                     (under the standing rule: approved by Ascender, no item)
    ascender case review ID --decision D --who W   the owner's plan review, typed in chat
                     [--quote "<reply with the code>"] [--note N]
                     (rework also works at the run's go, before any run was approved
                     or started: the plan goes back, and Ascender redrafts it from N)
    ascender case ask-launch ID --prep P           a prepared launch's card to the inbox, with
                     its cost (under the standing rule, a simulator run under the
                     cost limit is approved and started instead)
    ascender case approve-launch ID --prep P --code C --quote Q --who W   a launch go, in chat
    ascender case launch ID --prep P               start a launch the owner approved (or one
                     approved under the standing rule, while the rule still approves it)
    ascender case sync ID                          copy approvals and launches from the runtime;
                     each finished simulator run adds its line to guide/run-costs.jsonl
    ascender case draft ID                         the draft answer's go to the inbox (under
                     the standing rule: approved by Ascender and made final, no item)
    ascender case finalize ID --quote Q --who W    the draft's go, typed in chat
    ascender case return-draft ID --who W --note N
    ascender case verdict ID --level L --reason R [--condition K=V] [--evidence F]
                     [--workaround yes|no] [--missing M] [--why FIELD=REASON]
                     (unattended, `--level cant-tell` is refused: it always asks the owner)
    ascender case floor ID [--metric M]            the floor: when it started, which servers,
                     what changed, from saved data (cases/ID/floor.json and a copy in
                     the study); `ascender move-on` names it before the plan; no go
    ascender case check ID --tool T [options]      one toolbox check (load-and-mix, router,
                     measurement, compare) on saved data: <study>/checks/<n>-<tool>.json,
                     a file the study can cite; no go (ascender/survey.py)
    ascender case leads ID --file F [--study S]     the finding's leads list, a new version
                     (cases/ID/leads.json and a `leads-updated` event), checked against the
                     last one: a lead ruled in or out cites a file that holds it, a ruled-out
                     lead comes back only with new evidence, no lead is dropped, the first
                     list covers two kinds of cause; blocked on a day holds the finding as
                     wait-for does, blocked on a setup fix as ask-setup does; safe unattended.
                     With "ran": N in F, one step of the cheap loop in a rung 1 study
                     (ascender/cases/loop.py): the plan's scope is checked first, then the
                     step is counted, added to the plan's step log, and a `loop-step` event
    ascender case leads ID (--pin N | --veto N | --clear N) --who W [--note N]   the
                     owner pins a lead to the top, vetoes one, or clears it, in chat
    ascender case leads ID                         show the list
    ascender case ask-value ID --key K --question Q --why W [--lead N]   a fact only a
                     person knows; with a leads list, only once every lead is ruled in, ruled
                     out, set aside or blocked, none the session may run is open, and N is
                     a lead blocked needs-person (ascender/cases/exits.py)
    ascender case supply ID --key K (--value V | --unknown) --who W
    ascender case ask-try-again ID --key K --question Q --why W [--lead N]   at the
                     verdict, when the answer can't tell: ask whether the owner knows what is
                     missing, whether to try again, or to end it (a blind spot asks only for
                     a fact); with a leads list, refused as ask-value is
    ascender case escalate ID --to spotlights|simulator|rung3 --lead N [--measured F
                     --value V] [--rung3-case F]   leave a rung 1 study for a costly step as
                     a new round, each refused until its conditions are met: Spotlights (the
                     other kinds of cause ruled out or blocked, a code lead's module in the
                     checkout, doctor says available; its go always asks the owner); the
                     simulator (one setting sim_check says yes for, the problem measured, a
                     goal: rung 2); rung 3 (sim_check no, no effect or not established,
                     the hand-off check passes)
    ascender case untested ID --lead N [--rung3-case F]   the simulator can't model the
                     lead's setting and there is no rung 3 hand-off: the answer names it as
                     untested, with the reason (the draft is refused until it does)
    ascender case sim-check ID --lead N [--json]   BLIS's proof that the lead's setting
                     has no effect, written to the study's sim-check/lead-N.json for the
                     lead to be ruled out citing it; any other answer is refused, nothing
                     written; reads BLIS's field list only, no go
    ascender case try-again ID --key K --choice supply|try-again|end [--value V] [--note N]
                     --who W     the owner's answer to it, in chat
    ascender case hand-score ID --who W            after the owner filled hand-score.md
    ascender case stale ID --choice C --who W [--note N]   the owner's choice on a paused case
                     (Phase 5): before verdict close-resolved, re-baseline or keep-going;
                     from verdict on keep-going, close-resolved or new-finding
    ascender case action ID [--redraft] [--repo OWNER/NAME]   draft the hand-off, issue or
                     question (Phase 6); its question or go card to the inbox; files nothing
    ascender case file ID --dry-run                show the exact text and commands; files nothing
    ascender case file ID --quote Q --who W        file after the owner's issue go, typed in chat
                     (never when unattended, even with an inbox go: Q4)
    ascender case act ID --choice approved|shipped|rejected [--day D] --who W [--note N]
                     the owner's choice on a hand-off (shipped needs the day; rejected, a note)
    ascender case follow-up ID --judge held|not-held|check-again [--day D] --who W [--note N]
    ascender case tidy ID                          remove a closed case's checkouts, when safe
    ascender case wait-for ID --day D [--day D2] --why W   the finding waits until each
                     day's snapshot is saved (`ascender move-on` stops it as waiting-data
                     until then); safe unattended; `--clear --why W` ends it sooner
    ascender case ask-setup ID --need N --why W [--token-env VAR] [--seen TEXT]   a step
                     can't be done until something on the host or in its access is fixed
                     (N: capture, log-read or code-fetch): the preflight runs, one setup item
                     goes to the owner, and the finding waits, held as stuck, until the
                     preflight says N is ready (for capture, with env var VAR); `--seen`:
                     the step's own error, which the preflight can't check, so the wait also
                     needs the owner's `fixed`; safe unattended; `--clear --why W` ends it
    ascender case checkout ID --repo R --commit C [--why W]   a second checkout of repo R
                     at commit C for the same finding (code at another version is a free
                     read: fetched as Open fetches, never asked); safe unattended
    ascender case rung3 ID [--study S]             a config-only rung 3 case: groundwork's evidence
                     check, then the hand-off and its own rung 3 go card to the inbox (Phase 7)
    ascender case rung3-go ID --quote Q --who W    the owner's rung 3 go, typed in chat
                     (never when unattended, even with an inbox go: rung 3 needs
                     someone present)
    ascender case rung3-import ID --results DIR --who W [--id NAME]   the owner's test-cluster
                     results, imported as a linked study; fills the sim2real gain
    ascender case rung3-abandon ID --who W [--note N]   the owner says no, or no results will come
    ascender inbox [--all]                         the owner's items, answered ones first
    ascender inbox apply                           act on each answered item once
    ascender inbox show ITEM [--json]              one item: its words, choices, short code
                     (--json: and its digest)
    ascender inbox new --since TIME [--json]       items made at or after TIME that wait on
                     you, in groups, each ask-now, can-wait or tell-only; writes nothing
    ascender inbox answer ITEM --choice C --who W [--note N] [--value V] [--quote Q]
                     [--seen DIGEST] [--digest CODE]
                     the owner's answer, given in chat; a go needs --quote: the owner's
                     reply, verbatim, with the item's short code. On a cluster-change
                     card, --digest gives the code instead and the reply need not hold
                     it. --seen: refused when the item changed since `inbox show` gave
                     that digest. Writes no answer file
    ascender approvals [--json] [--start-approved] every go and launch, in every case (an
                     approval under the standing rule names the event that turned it on)
    ascender memory facts [--repo R] [--tag T]     approved knowledge facts that hold here
    ascender memory facts --case ID [--why]        the facts an agent on this case is given
    ascender memory looked-at --pool P [--fingerprint F] [--label L]

`--who` and `--quote` always come from the owner. A chat choice refuses
when the session is unattended; acting on an inbox answer does not. The
standing rule (`ascender standing-rule on|off`, findings guide design, owner
2026-11-25) decides which steps Ascender approves itself.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Optional

from ascender import github, guide, study_tools as tools_mod, inbox, unattended
from ascender.cases import apply as apply_mod, stages, store
from ascender.seams import approvals as approvals_mod, memory
from ascender.changes.stale import CHOICES as _STALE_ROWS

#: The choices on a paused finding (which of them its stage allows is checked
#: by ascender.cases.staleness).
STALE_CHOICES = tuple(c for c, _m in _STALE_ROWS)


def _ws(args: argparse.Namespace) -> Optional[Path]:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return None
    return Path(os.path.expanduser(args.workspace))


def _run(fn, args, step: Optional[str] = None) -> int:
    """Run one command. A step command (`step`: its name, a key of
    holds.COMMAND_STEPS) that refuses has its refusal recorded as a
    step-stopped event, when `ascender move-on` offers that step now (so the
    next list holds the finding as stuck, not as moving on). A permission
    refusal (unattended.Refused, or GitHub's NotAllowed) is never recorded."""
    ws = _ws(args)
    if ws is None:
        return 2
    before = _before(ws, args, step)
    try:
        rc = int(fn(ws, args) or 0)
        if step is not None and rc == 0:
            _record_no_change(ws, args, step, before)
        return rc
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except github.NotAllowed as exc:
        print(f"STOPPED: {exc}")
        return 1
    except (stages.StageError, approvals_mod.ApprovalError, tools_mod.ToolError,
            inbox.InboxError, store.CaseError, github.GitHubError) as exc:
        print(f"STOPPED: {exc}")
        if step is not None:
            _record_stop(ws, args, step, str(exc))
        return 1


def _before(ws: Path, args: argparse.Namespace, step: Optional[str]):
    from ascender.cases import holds
    if step is None or step in holds.QUIET_OK:
        return None
    return holds.before_step(ws, args.case_id)


def _record_no_change(ws: Path, args: argparse.Namespace, step: str, before) -> None:
    """A step that ran without error but changed nothing, while move-on
    offers it again, is recorded as stuck (holds.record_no_change)."""
    from ascender.cases import holds
    try:
        ev = holds.record_no_change(ws, args.case_id, step, before,
                                    by=getattr(args, "by", None) or "agent session")
    except Exception as exc:       # noqa: BLE001 - the step's own outcome stands
        print(f"(whether the step changed anything could not be checked: {exc})")
        return
    if ev is not None:
        print(f"recorded: finding {args.case_id} is stuck at this step: {holds.NO_CHANGE}. "
              "`ascender move-on` holds it until something changes (a change to the "
              "finding, to repos.yaml or cluster.yaml, or a new day's snapshot)")


def _record_stop(ws: Path, args: argparse.Namespace, step: str, text: str) -> None:
    """Record a step command's refusal (holds.record_refusal), and say so.
    Recording never changes the command's outcome: a problem is printed."""
    from ascender.cases import holds
    try:
        ev = holds.record_refusal(ws, args.case_id, step, text,
                                  by=getattr(args, "by", None) or "agent session")
    except Exception as exc:       # noqa: BLE001 - the refusal above is the outcome
        print(f"(the refusal could not be recorded: {exc})")
        return
    if ev is not None:
        print(f"recorded: finding {args.case_id} is stuck at this step until something "
              "changes (a change to the finding, to repos.yaml or cluster.yaml, or a new day's "
              "snapshot); "
              "`ascender move-on` holds it until then. If the refusal was a mistake in "
              "this command (a missing or wrong option), fix it and run the step again: "
              "a step that works ends it")


def _pairs(items: Optional[list[str]], what: str) -> dict[str, str]:
    out = {}
    for x in items or []:
        k, sep, v = x.partition("=")
        if not sep or not k.strip():
            raise stages.StageError(f"{what} {x!r}: give KEY=VALUE")
        out[k.strip()] = v.strip()
    return out


def _print_state(res: dict) -> None:
    c = res.get("case") or {}
    print(f"{c.get('case_id')}: {res.get('state')}; {store.state_words(c)}"
          + (f", waiting on {c.get('waiting')}" if c.get("waiting") else ""))
    for w in res.get("why") or []:
        print(f"- {w}")
    if res.get("item_id"):
        print(f"inbox: {res['item_id']}")


def _open(ws, a):
    _print_state(stages.open_case(ws, a.case_id, by=a.by, component=a.component))


def _recheck_commits(ws, a):
    res = stages.recheck_commits(ws, a.case_id, by=a.by)
    for line in res["found"]:
        print(f"found: {line}")
    for line in res.get("folded") or []:
        print(f"same question: {line}")
    for line in res.get("held") or []:
        print(f"not asked again: {line}")
    for line in res["still"]:
        print(f"still asked: {line}")
    print(f"{a.case_id}: {res['state']}")


def _plan(ws, a):
    _print_state(stages.record_plan(ws, a.case_id, by=a.by, study=a.study))


def _finish_reopen(ws, a):
    res = stages.finish_reopen(ws, a.case_id, by=a.by)
    print(f"{a.case_id}: its old round (round {res['round']}) is set aside; it is at Open "
          f"again. Next: `ascender case open {a.case_id}`.")


def _review(ws, a):
    _print_state(stages.review_plan(ws, a.case_id, a.decision, source="chat", who=a.who,
                                    quote=a.quote, note=a.note))


def _ask_launch(ws, a):
    print(json.dumps(stages.ask_launch(ws, a.case_id, a.prep, study=a.study), indent=1))


def _approve_launch(ws, a):
    print(json.dumps(stages.approve_launch(ws, a.case_id, a.prep, source="chat", code=a.code,
                                           quote=a.quote, who=a.who, study=a.study), indent=1))


def _launch(ws, a):
    print(json.dumps(stages.launch(ws, a.case_id, a.prep, by=a.by, study=a.study), indent=1))


def _sync(ws, a):
    c = stages.sync(ws, a.case_id)
    print(f"{a.case_id}: {len(c['approvals'])} approval(s), {len(c['launches'])} launch(es)")


def _draft(ws, a):
    _print_state(stages.draft_ready(ws, a.case_id, by=a.by, study=a.study))


def _finalize(ws, a):
    _print_state(stages.finalize(ws, a.case_id, source="chat", quote=a.quote, who=a.who))


def _return_draft(ws, a):
    _print_state(stages.return_draft(ws, a.case_id, who=a.who, source="chat", note=a.note))


def _verdict(ws, a):
    wk = {"yes": True, "no": False, None: None}[a.workaround]
    res = stages.verdict(ws, a.case_id, level=a.level, reason=a.reason, by=a.by,
                         conditions=_pairs(a.condition, "--condition"),
                         evidence_links=a.evidence, workaround=wk, missing=a.missing,
                         reasons=_pairs(a.why, "--why"), study=a.study)
    print(f"verdict: {res['file']}" if res["state"] == "written" else "verdict: already written")
    for n in res.get("close") or []:
        print(f"- {n}")
    if res.get("hand_score_item"):
        print(f"inbox: {res['hand_score_item']}")
    elif res.get("hand_score"):
        print(f"hand-score: {res['hand_score']}")
    _print_state(res)


def _ask_value(ws, a):
    q = store.LocalWorkQueue(ws)
    case = q.get(a.case_id)
    path, evs = stages.ask_value(ws, case, key=a.key, question=a.question, why=a.why, by=a.by,
                                 lead=a.lead)
    q.save(case)
    q.add_events(a.case_id, evs)
    print(f"inbox: {path}")


def _ask_try_again(ws, a):
    q = store.LocalWorkQueue(ws)
    case = q.get(a.case_id)
    path, evs = stages.ask_try_again(ws, case, key=a.key, question=a.question, why=a.why,
                                     by=a.by, lead=a.lead)
    q.save(case)
    q.add_events(a.case_id, evs)
    print(f"inbox: {path}")


def _try_again(ws, a):
    res = stages.try_again(ws, a.case_id, key=a.key, choice=a.choice, who=a.who,
                           source="chat", value=a.value, note=a.note)
    for n in res.get("checkouts") or []:
        print(f"- {n}")
    print(f"{a.case_id}: {res['state']}")
    _print_state(res)


def _supply(ws, a):
    if (a.value is None) == (not a.unknown):
        raise stages.StageError("give --value, or --unknown")
    stages.supply_value(ws, a.case_id, key=a.key, choice="unknown" if a.unknown else "supply",
                        value=a.value, who=a.who, source="chat", note=a.note)
    print(f"{a.case_id}: {a.key} recorded")


def _hand_score(ws, a):
    c = stages.record_hand_score(ws, a.case_id, who=a.who, source="chat")
    print(f"{a.case_id}: hand-score {c['hand_score']['total']} of {c['hand_score']['max']}")


def _stale(ws, a):
    from ascender.cases import staleness
    res = staleness.choose(ws, a.case_id, a.choice, who=a.who, source="chat", note=a.note)
    for n in res.get("checkouts") or []:
        print(f"- {n}")
    if res.get("baseline"):
        print(f"new baseline: {res['baseline']['snapshot_id']}")
    if res.get("new_case"):
        print(f"new finding: {res['new_case']}")
    _print_state(res)


def _stale_recommend(ws, a):
    from ascender.cases import staleness
    res = staleness.recommend(ws, a.case_id, a.choice, because=a.because, by=a.by,
                              evidence=a.evidence or ())
    look = res["look"]
    print(f"{a.case_id}: recommended {a.choice}; its flags on {look.get('day')}: "
          f"{look.get('summary')}")
    if res["state"] == "kept-going":
        print(f"kept going: {res['grant']}")
    else:
        print(f"waits for the owner's choice: {res['asks_you_because']}")
    _print_state(res)


def _recheck_recommend(ws, a):
    from ascender.cases import change_answers
    res = change_answers.recommend_recheck(ws, a.case_id, a.choice, because=a.because,
                                           by=a.by, evidence=a.evidence or ())
    print(f"{a.case_id}: suggested {a.choice} on {res['item_id']}; it waits for the owner's "
          "answer")
    _print_state(res)


def _action(ws, a):
    from ascender.cases import action
    res = action.draft(ws, a.case_id, by=a.by, redraft=a.redraft, repo=a.repo)
    print(f"{res['route']}: {res['file']}")
    if res.get("text"):
        for line in action.show_lines(res["text"]):
            print(line)
    _print_state(res)


def _file(ws, a):
    from ascender.cases import action
    if a.dry_run:
        res = action.file(ws, a.case_id, source="chat", dry_run=True)
        print("DRY RUN: nothing is filed and no program starts.")
        for line in action.show_lines(res):
            print(line)
        return 0
    if not (a.quote and a.who):
        raise stages.StageError("give --dry-run, or the owner's go: --quote and --who")
    res = action.file(ws, a.case_id, source="chat", quote=a.quote, who=a.who)
    f = res["filed"]
    print(("found filed before (nothing new filed): " if f.get("found_existing") else
           "filed: ") + str(f.get("url")))
    for n in res.get("checkouts") or []:
        print(f"- {n}")
    _print_state(res)


def _act(ws, a):
    from ascender.cases import action
    res = action.choose(ws, a.case_id, a.choice, who=a.who, source="chat", day=a.day,
                        note=a.note)
    if res.get("follow_up_on"):
        print(f"follow-up due {res['follow_up_on']}")
    for n in res.get("checkouts") or []:
        print(f"- {n}")
    _print_state(res)


def _follow_up(ws, a):
    from ascender.cases import action
    res = action.judge(ws, a.case_id, a.judge, who=a.who, source="chat", day=a.day,
                       note=a.note)
    if res.get("new_case"):
        print(f"new finding: {res['new_case']}")
    for n in res.get("checkouts") or []:
        print(f"- {n}")
    _print_state(res)


def _tidy(ws, a):
    from ascender.cases import action
    notes = action.tidy(ws, a.case_id, by=a.by)
    for n in notes:
        print(f"- {n}")
    if not notes:
        print(f"{a.case_id}: no checkout left to remove")


def _wait_for(ws, a):
    from ascender.cases import holds
    if a.clear:
        if a.day:
            raise stages.StageError("give --day or --clear, not both")
        holds.clear_wait(ws, a.case_id, why=a.why, by=a.by)
        print(f"{a.case_id}: it waits for no data now; the next run offers its step again")
        return
    res = holds.wait_for(ws, a.case_id, days=a.day or [], why=a.why, by=a.by)
    print(f"{a.case_id}: waits for data. {res['wait']['clears']}")


def _ask_setup(ws, a):
    if a.clear:
        if a.need or a.token_env or a.seen:
            raise stages.StageError("--clear ends the wait: give no --need, --token-env or "
                                    "--seen with it")
        res = stages.clear_setup(ws, a.case_id, why=a.why, by=a.by)
        print(f"{a.case_id}: it waits for no setup fix now; the next run offers its step again")
        for iid in res["closed"]:
            print(f"closed: setup item {iid} (no finding waits for it now)")
        return
    if not a.need:
        raise stages.StageError("say which ability the step needs (--need)")
    res = stages.ask_setup(ws, a.case_id, need=a.need, why=a.why, by=a.by,
                           token_env=a.token_env, seen=a.seen, probe=not a.no_probe)
    print(f"{a.case_id}: waits for a setup fix: {res['found']['why']}.")
    print(f"inbox: {res['item_id']} (setup: not a question; its one choice is `fixed`)")
    if res["hold"]:
        print(f"Goes on: {res['hold']['clears']}")


def _checkout(ws, a):
    res = stages.checkout_version(ws, a.case_id, repo=a.repo, commit=a.commit, by=a.by,
                                  why=a.why)
    if res["state"] == "same":
        print(f"{a.case_id}: its own checkout is already at {res['commit'][:12]}: "
              f"{res['path']}")
        return
    print(f"{a.case_id}: checkout {res['path']} at {res['commit'][:12]}"
          + (" (already there)" if res["state"] == "already" else ""))


def _rung3(ws, a):
    from ascender.cases import rung3
    res = rung3.prepare(ws, a.case_id, by=a.by, study=a.study)
    r3 = res["case"]["rung3"]
    print(f"hand-off: {r3['handoff_md']} (cost {r3['cost_text']})")
    _print_state(res)


def _rung3_go(ws, a):
    from ascender.cases import rung3
    res = rung3.approve(ws, a.case_id, source="chat", quote=a.quote, who=a.who)
    print(f"rung 3 approved by {a.who}; the owner sets up the test cluster and runs the "
          f"hand-off. When the results are ready: inbox item {res['results_item']}")
    _print_state(res)


def _rung3_import(ws, a):
    from ascender.cases import rung3
    res = rung3.import_results(ws, a.case_id, Path(a.results), who=a.who, source="chat",
                               cap_id=a.id)
    g = res.get("gain") or {}
    if res["state"] == "imported":
        print(f"study: {g.get('study')}")
        print(f"sim2real {g['metric']} {g['stat']}: " + (
            f"{g['before']:.4g} ms -> {g['after']:.4g} ms ({g['change']:+.4g} ms)"
            if g.get("change") is not None else f"not measured: {g.get('why')}"))
        if g.get("held_why"):
            print(f"held: {g.get('held')} ({g['held_why']})")
        print(res["next"])
    _print_state(res)


def _rung3_abandon(ws, a):
    from ascender.cases import rung3
    _print_state(rung3.abandon(ws, a.case_id, who=a.who, source="chat", note=a.note))


#: An item's state as `ascender inbox show` prints it (findings guide design,
#: owner 2026-11-25, "Words": an open inbox item "waits on you"). Its
#: --json keeps the stored state.
STATE_WORDS = {"open": "waiting on you", "answered": "answered", "handled": "handled"}


def _inbox(ws, a):
    rows = inbox.walk(ws)
    if not a.all:
        rows = [r for r in rows if r["state"] != "handled"]
    for r in rows:
        how = ("answered: run `ascender inbox apply`" if r["state"] == "answered" else
               f"waiting on you: answer in {r.get('answer_file')}, on the page, or in chat "
               f"(`ascender inbox answer {r['item_id']}`)" if r["state"] == "open"
               else "handled")
        print(f"{r['item_id']}  [{r.get('kind')}]  finding {r.get('case_id') or '-'}  {how}")
    if not rows:
        print("No inbox item waits on you.")


def _inbox_show(ws, a):
    it = inbox.find_item(ws, a.item_id)
    doc = {"item_id": it["item_id"], "kind": it.get("kind"), "state": inbox.status(ws, it),
           "case_id": it.get("case_id"), "pool_id": it.get("pool_id"), "day": it.get("day"),
           "choices": apply_mod.choices_for(it), "is_go": it.get("kind") in inbox.GO_KINDS,
           "short_code": it.get("short_code"), "prep_id": it.get("prep_id"),
           "answerable_here": it.get("kind") in apply_mod.ANSWERABLE,
           "answer_file": it.get("answer_file"), "words": inbox.item_text(it)}
    if a.json:
        doc["digest"] = inbox.item_digest(it)
    doc["plain"] = guide.item_plain_for(ws, it, doc["words"])
    if a.json:
        print(json.dumps(doc, indent=1, sort_keys=True))
        return
    print(f"{doc['item_id']}  [{doc['kind']}]  {STATE_WORDS.get(doc['state'], doc['state'])}  "
          f"finding {doc['case_id'] or '-'}")
    print(f"choices: {', '.join(doc['choices'])}"
          + (f"   short code: {doc['short_code']}" if doc["short_code"] else ""))
    p = doc["plain"]
    print(f"In plain words: {p['ask']}")
    if p.get("out_of_date"):
        print(p["out_of_date"])
    if p.get("affects"):
        print(f"What it affects: {p['affects']}")
    for c in p["choices"]:
        if c["plain"]:
            print(f"  {c['choice']}: {c['plain']}")
    if p.get("suggest"):
        print(p["suggest"])
    print("The full text:")
    print(doc["words"].rstrip())


def _inbox_new(ws, a):
    from ascender import inbox_new
    doc = inbox_new.listing(ws, a.since)
    if a.json:
        print(json.dumps(doc, indent=1, sort_keys=True))
        return
    for line in inbox_new.lines(doc):
        print(line)


def _inbox_answer(ws, a):
    try:
        res = apply_mod.answer(ws, a.item_id, choice=a.choice, who=a.who, source="chat",
                               note=a.note, value=a.value, quote=a.quote, seen=a.seen,
                               digest=a.digest)
    except (stages.StageError, approvals_mod.ApprovalError, tools_mod.ToolError,
            inbox.InboxError, store.CaseError, unattended.Refused):
        raise
    except ValueError as exc:      # a stage's own error (rung 3, action, staleness...)
        print(f"STOPPED: {exc}")
        return 1
    print(f"done: {res['item_id']} ({res['kind']}): {res['result']}")
    if res["kind"] == "cluster-change" and res["choice"] == "go":
        from ascender import owner_words
        print(owner_words.WARNING)


def _inbox_apply(ws, a):
    res = apply_mod.apply(ws, by=a.by)
    return 1 if res["left"] else 0


def _approvals(ws, a):
    appr = approvals_mod.local(ws)
    if a.start_approved:
        apply_mod.start_approved(ws, by=a.by, appr=appr)
    doc = apply_mod.listing(ws, appr)
    if a.json:
        print(json.dumps(doc, indent=1, sort_keys=True))
    else:
        for line in apply_mod.lines(doc):
            print(line)


def _facts(ws, a):
    import yaml
    if a.case:
        doc = memory.local(ws).for_case(store.LocalWorkQueue(ws).get(a.case))
        if a.json:
            print(json.dumps(doc, indent=1, sort_keys=True))
            return
        comps = ", ".join(doc["components"]) if doc["components"] else \
            "can't tell (a flag names none), so all"
        print(f"Facts for finding {a.case} (components: {comps}; conditions stated: "
              f"{len(doc['conditions'])}):")
        for f in doc["facts"]:
            print(f"{f['path']}  [{f['type']}]  {f['title']}")
            if f["unchecked"]:
                print("    unchecked here: " + ", ".join(f["unchecked"]))
        if not doc["facts"]:
            print("No approved fact matches this finding.")
        if a.why:
            for r in doc["left_out"]:
                print(f"  not given: {r['path']}: {r['why']}")
        return
    cluster = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8"))["cluster_id"]
    for f in memory.local(ws).facts(cluster, repo=a.repo, tags=a.tag or ()):
        print(f"{f['path']}  [{f['type']}]  {f['title']}")


def _looked_at(ws, a):
    rows = memory.local(ws).looked_at(a.pool, fingerprints=a.fingerprint or (), label=a.label)
    for r in rows:
        print(f"{r['case_id']}  {store.state_words(r)}  matched {', '.join(r['matched'])}")
    if not rows:
        print("No finding has looked at this.")


def add_case_commands(sub: "argparse._SubParsersAction") -> None:
    from ascender.cases import holds

    def cmd(name, fn, help_, *, by=True, study=False):
        p = sub.add_parser(name, help=help_)
        p.add_argument("case_id")
        p.add_argument("--workspace", default=None)
        if by:
            p.add_argument("--by", default="agent session", help="who runs this step")
        if study:
            p.add_argument("--study", default=None, help="which study, when there are several")
        # A step command's refusal is recorded (holds.COMMAND_STEPS).
        step = name if name in holds.COMMAND_STEPS else None
        p.set_defaults(func=lambda a, fn=fn, step=step: _run(fn, a, step))
        return p

    p = cmd("open", _open, "make the checkout and the study (Open)")
    p.add_argument("--component", default=None)
    cmd("recheck-commits", _recheck_commits, "look again for each commit the finding asked "
        "you for; one recorded data now names is no longer asked")
    cmd("plan", _plan, "record the plan and put its go in the inbox (or approve it under "
        "the standing rule)", study=True)
    cmd("finish-reopen", _finish_reopen, "set aside the old round a reopened finding still "
        "holds (its approved plan, answer, verdict), so it plans and runs again")
    p = cmd("review", _review, "the owner's plan review, typed in chat (rework also at the "
            "run's go, before any run was approved or started)", by=False)
    p.add_argument("--decision", required=True, choices=stages.REVIEWS,
                   help="approve, edit and deny at plan review; rework there or at the run's "
                        "go, before any run")
    p.add_argument("--who", required=True)
    p.add_argument("--quote", default=None, help="approve: the owner's reply, with the code")
    p.add_argument("--note", default=None, help="rework: what to change; Ascender redrafts "
                                                "the plan from it")
    for name, fn, help_ in (("ask-launch", _ask_launch, "a launch's card to the inbox (or "
                             "approve and start it under the standing rule)"),
                            ("launch", _launch, "start a launch the owner approved, or one "
                             "approved under the standing rule")):
        p = cmd(name, fn, help_, study=True)
        p.add_argument("--prep", required=True)
    p = cmd("approve-launch", _approve_launch, "the owner's launch go, typed in chat",
            by=False, study=True)
    p.add_argument("--prep", required=True)
    p.add_argument("--code", required=True)
    p.add_argument("--quote", required=True)
    p.add_argument("--who", required=True)
    cmd("sync", _sync, "copy approvals and launches from the runtime", by=False)
    cmd("draft", _draft, "put the draft answer's go in the inbox (or approve it under the "
        "standing rule)", study=True)
    p = cmd("finalize", _finalize, "the draft answer's go, typed in chat", by=False)
    p.add_argument("--quote", required=True)
    p.add_argument("--who", required=True)
    p = cmd("return-draft", _return_draft, "the owner sends the draft back", by=False)
    p.add_argument("--who", required=True)
    p.add_argument("--note", required=True)
    p = cmd("verdict", _verdict, "write verdict.json", study=True)
    p.add_argument("--level", required=True, choices=tuple(stages.LEVELS))
    p.add_argument("--reason", required=True)
    p.add_argument("--condition", action="append", metavar="KEY=VALUE")
    p.add_argument("--evidence", action="append")
    p.add_argument("--workaround", choices=("yes", "no"), default=None)
    p.add_argument("--missing", action="append")
    p.add_argument("--why", action="append", metavar="FIELD=REASON",
                   help="why a ledger field is empty")
    p = cmd("ask-value", _ask_value, "ask the owner for a value the finding needs (with a "
            "leads list: only once every lead is closed, about a lead only a person knows)")
    p.add_argument("--key", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--why", required=True)
    p.add_argument("--lead", default=None, metavar="N",
                   help="the lead blocked needs-person the question is about (needed when "
                        "the finding has a leads list)")
    p = cmd("supply", _supply, "the owner supplies a value, in chat", by=False)
    p.add_argument("--key", required=True)
    p.add_argument("--value", default=None)
    p.add_argument("--unknown", action="store_true")
    p.add_argument("--who", required=True)
    p.add_argument("--note", default=None)
    p = cmd("ask-try-again", _ask_try_again, "at the verdict, when the answer can't tell: "
            "ask the owner whether to try again (with a leads list: only once every lead is "
            "closed)")
    p.add_argument("--key", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--why", required=True)
    p.add_argument("--lead", default=None, metavar="N",
                   help="the lead blocked needs-person it is about (default: every lead "
                        "blocked so)")
    p = cmd("try-again", _try_again, "the owner's answer to a try-again question, in chat",
            by=False)
    p.add_argument("--key", required=True)
    p.add_argument("--choice", required=True,
                   choices=tuple(c for c, _m in stages.TRY_AGAIN_CHOICES))
    p.add_argument("--value", default=None)
    p.add_argument("--who", required=True)
    p.add_argument("--note", default=None)
    p = cmd("hand-score", _hand_score, "store the owner's hand-score", by=False)
    p.add_argument("--who", required=True)
    p = cmd("stale", _stale, "the owner's choice on a finding paused as stale, in chat", by=False)
    p.add_argument("--choice", required=True, choices=STALE_CHOICES)
    p.add_argument("--who", required=True)
    p.add_argument("--note", default=None)
    p = cmd("stale-recommend", _stale_recommend, "Ascender's recommendation on a finding "
            "paused as stale, after looking; a keep-going the standing rule's check passes "
            "is applied")
    p.add_argument("--choice", required=True, choices=STALE_CHOICES)
    p.add_argument("--because", required=True, help="what you looked at, and what it showed")
    p.add_argument("--evidence", action="append", metavar="FILE",
                   help="a workspace file that shows it (again for more)")
    p = cmd("recheck-recommend", _recheck_recommend, "Ascender's suggestion on the change "
            "re-check of a finding a change reopened, saved as a choice; it chooses nothing")
    p.add_argument("--choice", required=True, choices=("keep-open", "close-again"))
    p.add_argument("--because", required=True, help="what you looked at, and what it showed")
    p.add_argument("--evidence", action="append", metavar="FILE",
                   help="a workspace file that shows it (again for more)")
    # Phase 6: actions out and follow-up.
    p = cmd("action", _action, "draft the hand-off, issue or question; files nothing")
    p.add_argument("--redraft", action="store_true", help="write the draft again from the finding")
    p.add_argument("--repo", default=None, help="OWNER/NAME, when the clone's origin is not "
                   "on GitHub")
    p = cmd("file", _file, "file the approved issue (or --dry-run)", by=False)
    p.add_argument("--dry-run", action="store_true", help="show the text; file nothing")
    p.add_argument("--quote", default=None, help="the owner's go, with the code")
    p.add_argument("--who", default=None)
    p = cmd("act", _act, "the owner's choice on a hand-off, in chat", by=False)
    p.add_argument("--choice", required=True, choices=("approved", "shipped", "rejected"))
    p.add_argument("--day", default=None, help="shipped: the day it shipped (YYYY-MM-DD)")
    p.add_argument("--who", required=True)
    p.add_argument("--note", default=None)
    p = cmd("follow-up", _follow_up, "the owner's judge of a follow-up, in chat", by=False)
    p.add_argument("--judge", required=True, choices=("held", "not-held", "check-again"))
    p.add_argument("--day", default=None, help="check-again: the day (YYYY-MM-DD)")
    p.add_argument("--who", required=True)
    p.add_argument("--note", default=None)
    cmd("tidy", _tidy, "remove a done finding's checkouts that are safe to remove")
    p = cmd("wait-for", _wait_for, "record that the finding waits until a day's snapshot is "
            "saved (safe unattended: a wait, not your choice); --clear ends it")
    p.add_argument("--day", action="append", metavar="YYYY-MM-DD",
                   help="the day whose snapshot it waits for (again for more days)")
    p.add_argument("--why", required=True, help="why it waits (the plan's or the owner's words)")
    p.add_argument("--clear", action="store_true", help="end the wait before the day is saved")
    p = cmd("ask-setup", _ask_setup, "a step can't be done until something on this machine "
            "or in its access is fixed: one setup item for the owner, and the finding waits "
            "until the preflight says it is ready (safe unattended); --clear ends it")
    from ascender import preflight
    p.add_argument("--need", choices=preflight.ABILITIES, default=None,
                   help="the ability the step needs")
    p.add_argument("--why", required=True, help="what the step needed it for")
    p.add_argument("--token-env", default=None, metavar="VAR",
                   help="for capture: the NAME of the env var the study's capture reads the "
                        f"key from (default {preflight.DEFAULT_TOKEN_ENV}); never its value")
    p.add_argument("--seen", default=None, metavar="TEXT",
                   help="the step's own error, when it was refused in a way the preflight "
                        "can't check (a log-read login that was refused, a permission the "
                        "preflight does not test), or with --no-probe (the key is not "
                        "tried); the wait then ends on the owner's `fixed`. A metrics key "
                        "that ran out or has no access shows in the preflight as not "
                        "ready, so it needs no --seen. Never put a key in it")
    p.add_argument("--clear", action="store_true", help="end the wait before it is fixed")
    p.add_argument("--no-probe", action="store_true",
                   help="send nothing: don't check that Prometheus answers on its port, "
                        "and don't try the metrics key with a small read-only query")
    p = cmd("checkout", _checkout, "a second checkout of one repo at another commit, for "
            "the same finding (fetched as Open fetches; safe unattended)")
    p.add_argument("--repo", required=True, help="the repo, as repos.yaml names it")
    p.add_argument("--commit", required=True, help="the commit (7 to 40 hex digits)")
    p.add_argument("--why", default=None, help="what the study reads it for")
    # Phase 7: the rung 3 hand-off.
    cmd("rung3", _rung3, "check the evidence, write the rung 3 hand-off, put its go in the "
        "inbox", study=True)
    p = cmd("rung3-go", _rung3_go, "the owner's rung 3 go, typed in chat", by=False)
    p.add_argument("--quote", required=True, help="the owner's reply, with the code")
    p.add_argument("--who", required=True)
    p = cmd("rung3-import", _rung3_import, "import the owner's rung 3 results as a linked "
            "study", by=False)
    p.add_argument("--results", required=True, help="the results run folder "
                   "(.../workspace/runs/<run>)")
    p.add_argument("--who", required=True, help="who said the results are ready")
    p.add_argument("--id", default=None, help="the telemetry folder's name in the study")
    p = cmd("rung3-abandon", _rung3_abandon, "the owner says no to rung 3, or no results "
            "will come", by=False)
    p.add_argument("--who", required=True)
    p.add_argument("--note", default=None)
    # The cheap-loop plan, phase 2: the floor and the toolbox (ascender/survey.py).
    from ascender import survey
    survey.add_case_commands(cmd)
    # The cheap-loop plan, phase 3: the leads list (ascender/cases/leads.py).
    from ascender.cases import leads
    leads.add_case_commands(cmd)
    # The cheap-loop plan, phase 5: the study's exits (ascender/cases/exits.py).
    from ascender.cases import exits
    exits.add_case_commands(cmd)


def add_top(top: "argparse._SubParsersAction") -> None:
    i = top.add_parser("inbox", help="the owner's inbox items; `apply` acts on answers")
    i.add_argument("--workspace", default=None)
    i.add_argument("--all", action="store_true", help="handled items too")
    i.set_defaults(func=lambda a: _run(_inbox, a))
    isub = i.add_subparsers(dest="inbox_command")
    ap = isub.add_parser("apply", help="act on each answered item once")
    ap.add_argument("--workspace", default=None)
    ap.add_argument("--by", default="ascender inbox apply")
    ap.set_defaults(func=lambda a: _run(_inbox_apply, a))
    sh = isub.add_parser("show", help="one item: its words, choices and short code")
    sh.add_argument("item_id")
    sh.add_argument("--workspace", default=None)
    sh.add_argument("--json", action="store_true")
    sh.set_defaults(func=lambda a: _run(_inbox_show, a))
    nw = isub.add_parser("new", help="items made at or after a time that wait on you, in "
                         "groups; writes nothing")
    nw.add_argument("--since", required=True, help="an RFC3339 time, such as when the run "
                    "started (or the last listing's next_since)")
    nw.add_argument("--workspace", default=None)
    nw.add_argument("--json", action="store_true")
    nw.set_defaults(func=lambda a: _run(_inbox_new, a))
    an = isub.add_parser("answer", help="the owner's answer to one item that waits on "
                         "them, given in chat (writes no answer file)")
    an.add_argument("item_id")
    an.add_argument("--workspace", default=None)
    an.add_argument("--choice", required=True)
    an.add_argument("--who", required=True, help="the owner's name")
    an.add_argument("--note", default=None)
    an.add_argument("--value", default=None, help="a value the choice needs (a fact, a day, "
                    "a results folder)")
    an.add_argument("--quote", default=None, help="the owner's reply, verbatim (a go: with "
                    "the item's short code); the event keeps it")
    an.add_argument("--seen", default=None, metavar="DIGEST",
                    help="the item's digest from `inbox show --json`: refused when the item "
                         "changed since")
    an.add_argument("--digest", default=None, metavar="CODE",
                    help="a go on a cluster-change card: the card's short code, passed by "
                         "the agent; the owner's reply need not hold it. Every other go "
                         "still needs the code in --quote")
    an.set_defaults(func=lambda a: _run(_inbox_answer, a))

    p = top.add_parser("approvals", help="every go and launch, in every finding")
    p.add_argument("--workspace", default=None)
    p.add_argument("--json", action="store_true")
    p.add_argument("--start-approved", action="store_true",
                   help="launch the goes already given that have not launched")
    p.add_argument("--by", default="agent session")
    p.set_defaults(func=lambda a: _run(_approvals, a))

    m = top.add_parser("memory", help="the ledger and knowledge facts")
    msub = m.add_subparsers(dest="memory_command", required=True)
    f = msub.add_parser("facts", help="approved facts that hold on this cluster")
    f.add_argument("--workspace", default=None)
    f.add_argument("--repo", default=None)
    f.add_argument("--tag", action="append")
    f.add_argument("--case", default=None, metavar="ID", help="the facts for this finding "
                   "(cluster, components, conditions)")
    f.add_argument("--why", action="store_true", help="with --case: say why each other "
                   "fact is not given")
    f.add_argument("--json", action="store_true")
    f.set_defaults(func=lambda a: _run(_facts, a))
    la = msub.add_parser("looked-at", help="findings that already looked at this")
    la.add_argument("--workspace", default=None)
    la.add_argument("--pool", required=True)
    la.add_argument("--fingerprint", action="append")
    la.add_argument("--label", default=None)
    la.set_defaults(func=lambda a: _run(_looked_at, a))
