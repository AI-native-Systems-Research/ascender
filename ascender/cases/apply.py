"""Acting on the owner's inbox answers, and listing every go (plan Phase 4).

`ascender inbox apply` reads each answered item once and acts on it:

    plan-approval     go: approve the plan (the go is checked, then used
                      once); rework or no: send it back; deny: end it
    draft-approval    go: the draft becomes the final answer; no: send it back
    launch-approval   go: the runtime approves it from the answer file, then
                      the launch starts (one simulator run at a time)
    try-again         supply (with value), try-again (note: how) or end, at a
                      "can't tell" verdict (stages.try_again)
    blind-spot        supply (with value) or unknown: a dated fact
    hand-score        scored: the table in hand-score.md becomes the total
    staleness         close-resolved, re-baseline or keep-going on a case the
                      change check paused (Phase 5, ascender.cases.staleness);
                      from verdict on keep-going, close-resolved or new-finding
    issue-approval    go: file the issue or question (the go is checked, then
                      used once); no: recorded, the case stays at Action. An
                      unattended run never files, even with an inbox go (Q4):
                      the item stays answered for an attended session
    handoff           approved, shipped (with value: the day) or rejected
                      (ascender.cases.action)
    follow-up         held, not-held or check-again (with value: the day)
                      (ascender.cases.followup)
    code-review       the owner's answer to a review draft: noted puts a note
                      on each open case it names; open-case and ignore are
                      recorded (the owner opens a case in chat). The
                      review's own questions (fetched, supplied, skip): the
                      review is prepared again at once with the answer
                      (ascender.codereview.answer_ask); fetched counts only
                      once the commit is found
    rung3-approval    go: the rung 3 hand-off is approved (the go is checked by
                      groundwork, then used once); no: declined, the case goes
                      on without a sim2real gain (Phase 7, ascender.cases.rung3).
                      Rung 3 needs someone present: an unattended run never
                      accepts the go, even from the inbox; the item stays
                      answered and unused for an attended session
    rung3-results     ready (with value: the run folder): the results are
                      imported as a linked study; abandon: none will come
    fact-approval     approve or reject a draft fact, named by its sha256
                      (Phase 8, ascender.knowledge)
    rule-approval     approve or reject a draft cluster rule, named by its
                      sha256 (Phase 8, ascender.rules.drafts)
    rule-change       approve or reject the owner's change to one rule's fit
                      for one pool (on, off, levels), named by its sha256
                      (ascender.rules.change)
    cluster-change    go: cluster.yaml is changed as drafted (the go is
                      checked: the card's short code, the owner's name, and
                      the file unchanged since the draft; in chat the code
                      may come with --digest, issue #418); no: rejected.
                      Never unattended, even from an answer file: the item
                      stays answered for an attended session
                      (ascender.cluster_change, owner 2026-12-02)
    setup             fixed: the preflight runs again (ascender.preflight); once
                      it says the ability is ready, every finding that waited
                      for it goes on. Still not ready: refused, so the item
                      waits; the owner's `fixed` is kept on each wait, so a
                      later preflight that says ready lets it go on (and an
                      answer file is tried again on the next run)
    rule-promotion    approve or decline a cluster rule proposed for the
                      generic library, named by its sha256 (Phase 8,
                      ascender.rules.promote)
    epp-rollout,      Phase 5's change items: confirm an EPP, close a
    change-recheck,   re-checked case again, or record the choice
    metric-change,    (ascender.cases.change_answers). Only a re-check names
    pool-change       a case
    traffic-stop      confirm-epp: `ascender pool confirm-epp` with the
                      router named in value (or a one-word note); wait or
                      say: recorded (ascender.cases.change_answers)
    merge-offer       merge: `ascender case merge`, with the note as the
                      reason; keep-apart: recorded
                      (ascender.cases.change_answers)
    grouping-unsure  one-case or separate: the flags still waiting are
                     grouped (ascender.cases.group.apply); watch-only: they
                     stop waiting and no finding opens; say (with note):
                     recorded, they wait for the next grouping (issue #501)
    no-effect        goal (the goal in value): `ascender case goal`; close:
                     `ascender case close` as nothing to do; add-goal:
                     recorded, with the steps (ascender.cases.no_goal_answers, #494)
    waste-goal       yes / no: an `ascender objective change` draft that
                     sets the pool's waste key on / off; the owner still
                     approves it with the short code (#494)
    other kinds      answered in chat with the command the item names

It may run unattended: every action rests on an answer file the owner
wrote (A2). It never writes an answer, and never approves from a chat
quote.

Under the owner's standing rule (findings guide design, owner 2026-11-25;
ascender/standing_rule.py decides what qualifies), the steps Ascender
approves itself (a plan, a draft answer, a simulator run under the cost
limit) write no inbox item at all: ascender.cases.stages approves them and
moves on, so nothing here acts on them. Only the owner's gos and the truly
unclear questions still come as items. With the rule off, every item is as
before.

`ascender approvals` lists every approval and every launch, in every case,
at the start of each session, so a go the owner did not give is visible;
launches made while unattended are marked. An approval under the standing
rule says so, and names the event that turned the rule on (who, the day,
the event's ID). Every approval the rule gives is listed: a plan, a draft
answer and a launch (from each study), a telemetry capture (its
capture.json), and a decision fact or a sweep rule (the workspace's events;
a sweep rule names no finding, so its row says "-"). `--start-approved` launches the goes already given (in
chat or the inbox) that have not launched yet, and the launches approved
under the standing rule: an unattended session may do this too (A2, Q4).
Each goes through stages.launch, which starts one approved under the rule
only while the rule still approves it.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ascender import github, study_tools as tools_mod, inbox, ledger, unattended
from ascender.cases import ended_cards, group, no_goal_answers, stages, store
from ascender.cases import change_answers
from ascender.seams import approvals as approvals_mod

NEVER_UNATTENDED = ("not acted on: an unattended run never files an issue, even with an "
                    "inbox go (Q4); an attended `ascender inbox apply` files it")
CLUSTER_NEVER_UNATTENDED = ("not acted on: an unattended run never changes cluster.yaml, even "
                            "with an inbox go (owner, 2026-12-02); an attended `ascender inbox "
                            "apply` does it")


def _case_of(ws: Path, item: Mapping[str, Any]) -> dict[str, Any]:
    cid = item.get("case_id")
    if not cid:
        raise stages.StageError("the item names no finding")
    return store.LocalWorkQueue(ws).get(str(cid))


def _raw_answer(ws: Path, iid: str) -> dict[str, str]:
    data = inbox._regular(inbox.answer_path(ws, iid), "answer")
    item = inbox.find_item(ws, iid)
    return inbox.parse_answer(data, old_item=inbox.is_old_item(item["path"]))


def apply_one(ws: Path, item: Mapping[str, Any], *, tools: tools_mod.StudyTools,
              appr: approvals_mod.LocalApprovals, by: str,
              environ: Optional[Mapping[str, str]] = None) -> str:
    """Act on one item answered in its answer file. Returns what happened;
    raises when nothing may be done (the item stays answered, for the owner
    to see)."""
    iid, kind = str(item["item_id"]), item.get("kind")
    if kind == "issue-approval" and unattended.is_set(environ):
        raise stages.StageError(NEVER_UNATTENDED)
    if kind == "cluster-change" and unattended.is_set(environ):
        raise stages.StageError(CLUSTER_NEVER_UNATTENDED)
    if kind in inbox.GO_KINDS:
        fields = _raw_answer(ws, iid)
        # The checks inbox.read_answer makes on every other answer: a no,
        # rework or deny is acted on here, and nothing else checks who
        # wrote it or which card it answers.
        if fields.get("item") and fields["item"] != iid:
            raise inbox.InboxError(f"the answer is for item {fields['item']!r}, not {iid!r}")
        inbox.check_who(fields.get("who"))
        ans = {"item_id": iid, "kind": kind, "source": "inbox",
               "choice": (fields.get("choice") or "").strip().lower(),
               "who": (fields.get("who") or "").strip(), "note": fields.get("note"),
               "fields": fields}
        if kind == "cluster-change":
            ans["text"] = inbox.answer_text(ws, iid)
    else:
        ans = inbox.read_answer(ws, iid)
        if ans is None:
            raise stages.StageError("no answer yet")
        ans = dict(ans, source="inbox")
    return act(ws, item, ans, tools=tools, appr=appr, by=by, environ=environ)


def act(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *,
        tools: tools_mod.StudyTools, appr: approvals_mod.LocalApprovals, by: str,
        environ: Optional[Mapping[str, str]] = None) -> str:
    """Act on one answer, from whichever source: `inbox` (the answer file),
    or `chat` / `ui` (typed just now; a go then carries what the owner typed,
    with the short code, as `quote`). The same code for all three.

    A card of a done finding that can never work now (issue #37) is not
    refused: nothing about the finding is acted on, and the result says how the finding ended
    and which finding to work on instead; the caller marks the card handled
    with it. While the answer is acted on, a close it causes leaves this
    card for the caller (ended_cards.answering).

    One part of a dead card's answer is still kept: a commit the owner
    gives. It is a fact about the pool, which other findings of the same
    pool and baseline day read (versions.supplied_for_pool)."""
    dead = ended_cards.dead_card_words(ws, item)
    if dead:
        return dead + _keep_late_commit(ws, item, ans, environ=environ)
    with ended_cards.answering(str(item["item_id"])):
        return _act(ws, item, ans, tools=tools, appr=appr, by=by, environ=environ)


def late_commit_key(ws: Path, item: Mapping[str, Any]) -> Optional[str]:
    """The `commit:*` key a blind-spot card asks, or None for any other card."""
    if item.get("kind") != "blind-spot" or not item.get("case_id"):
        return None
    try:
        case = _case_of(ws, item)
    except store.CaseError:
        return None
    key = next((str(b["key"]) for b in case.get("blind_spots") or []
                if b.get("item_id") == str(item["item_id"])), None)
    return key if key and key.startswith("commit:") else None


def _keep_late_commit(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *,
                      environ: Optional[Mapping[str, str]]) -> str:
    """A commit given on a done finding's card: kept for the pool. Returns
    the words to add to the card's result ("" when there is nothing to keep)."""
    key = late_commit_key(ws, item)
    if key is None or str(ans.get("choice") or "").strip().lower() != "supply":
        return ""
    iid = str(item["item_id"])
    try:
        case = stages.supply_value(
            ws, str(item["case_id"]), key=key, choice="supply",
            who=str(ans.get("who") or ""), source=str(ans.get("source") or "inbox"),
            value=ans.get("value"), note=None, item_id=iid, environ=environ)
    except stages.StageError as exc:
        return f"; the commit was not kept: {exc}"
    value = next((f["value"] for f in reversed(case.get("supplied_facts") or [])
                  if f.get("item_id") == iid and f.get("key") == key), ans.get("value"))
    return f"; the commit you gave is kept for the pool ({key} {value})"


def _act(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *,
         tools: tools_mod.StudyTools, appr: approvals_mod.LocalApprovals, by: str,
         environ: Optional[Mapping[str, str]] = None) -> str:
    iid, kind = str(item["item_id"]), item.get("kind")
    src = str(ans.get("source") or "inbox")
    live = src in ledger.LIVE_SOURCES
    if kind == "issue-approval" and unattended.is_set(environ):
        raise stages.StageError(NEVER_UNATTENDED)
    if kind == "cluster-change":
        from ascender import cluster_change
        if unattended.is_set(environ):
            raise stages.StageError(CLUSTER_NEVER_UNATTENDED)
        try:
            return cluster_change.answer(ws, item, ans, environ=environ)
        except cluster_change.ClusterChangeError as exc:
            raise stages.StageError(str(exc)) from None
    if kind in inbox.GO_KINDS:
        choice = str(ans.get("choice") or "").strip().lower()
        who, note = str(ans.get("who") or "").strip(), ans.get("note")
        # The go itself: the item (answer file), or what the owner typed.
        go = ({"item": None, "quote": ans.get("quote"), "who": who} if live
              else {"item": iid})
        # The card answered here is marked handled by the caller, with the
        # answer's digest; review_plan and finalize close only other cards.
        spend = {"answering": iid} if kind in ("plan-approval", "draft-approval") else {}
        case = _case_of(ws, item)
        if kind == "plan-approval":
            if choice == "go":
                stages.review_plan(ws, case["case_id"], "approve", source=src, **go,
                                   **spend, tools=tools, appr=appr, environ=environ)
                return "plan approved"
            if choice in ("rework", "no", "deny"):
                stages.review_plan(ws, case["case_id"], "deny" if choice == "deny" else
                                   "rework", source=src, who=who, note=note, item=iid,
                                   tools=tools, appr=appr, environ=environ)
                return "plan denied" if choice == "deny" else "plan sent back for rework"
            raise stages.StageError(f"choice {choice!r}: write go, rework or deny")
        if kind == "draft-approval":
            if choice == "go":
                stages.finalize(ws, case["case_id"], source=src, **go, **spend,
                                tools=tools,
                                appr=appr, environ=environ)
                return "draft answer is final"
            if choice == "no":
                stages.return_draft(ws, case["case_id"], who=who, source=src, note=note,
                                    item=iid, tools=tools, environ=environ)
                return "draft sent back"
            raise stages.StageError(f"choice {choice!r}: write go or no")
        if kind == "launch-approval":
            if choice != "go":
                return "not approved (the answer is not a go)"
            prep = str(item.get("prep_id") or "")
            sp = _launch_study(ws, case, prep, appr)
            typed = ({"code": str(item.get("short_code") or ""), "quote": ans.get("quote"),
                      "who": who} if live else {})
            stages.approve_launch(ws, case["case_id"], prep, source=src, appr=appr,
                                  study=str(sp.relative_to(ws)), **typed)
            try:
                stages.launch(ws, case["case_id"], prep, by=by, appr=appr,
                              study=str(sp.relative_to(ws)))
            except stages.StageError as exc:
                return f"approved; not launched yet: {exc}"
            return "approved and launched"
        if kind == "issue-approval":
            from ascender.cases import action
            if choice == "go":
                res = action.file(ws, case["case_id"], source=src, **go, tools=tools,
                                  appr=appr, environ=environ)
                return (f"found filed before: {res['filed']['url']}" if res["state"] == "found"
                        else f"filed: {res['filed']['url']}" if res["state"] == "filed"
                        else f"already filed: {res['filed']['url']}")
            if choice == "no":
                action.decline_issue(ws, case["case_id"], who=who, source=src, note=note,
                                     item=iid, environ=environ)
                return "not filed; the draft waits for a new version or a rejection"
            raise stages.StageError(f"choice {choice!r}: write go or no")
        if kind == "rung3-approval":
            from ascender.cases import rung3
            if choice == "go":
                rung3.refuse_unattended(environ)     # before anything is checked
                res = rung3.approve(ws, case["case_id"], source=src, **go, tools=tools,
                                    appr=appr, environ=environ)
                return f"rung 3 hand-off approved; results item {res['results_item']}"
            if choice == "no":
                rung3.abandon(ws, case["case_id"], who=who, source=src, note=note,
                              item=iid, environ=environ)
                return "rung 3 hand-off declined"
            raise stages.StageError(f"choice {choice!r}: write go or no")
    if kind == "code-review":
        return _code_review(ws, item, ans, by=by)
    if kind == "fact-approval":
        from ascender import knowledge
        try:
            return knowledge.answer(ws, item, ans, environ=environ)
        except knowledge.KnowledgeError as exc:
            raise stages.StageError(str(exc)) from None
    if kind == "rule-approval":
        from ascender.rules import drafts
        try:
            return drafts.answer(ws, item, ans, environ=environ)
        except drafts.DraftError as exc:
            raise stages.StageError(str(exc)) from None
    if kind == "rule-change":
        from ascender.rules import change, drafts
        try:
            return change.answer(ws, item, ans, environ=environ)
        except drafts.DraftError as exc:          # ChangeError is one too
            raise stages.StageError(str(exc)) from None
    if kind == "rule-promotion":
        from ascender.rules import promote
        try:
            return promote.answer(ws, item, ans, environ=environ)
        except promote.PromoteError as exc:
            raise stages.StageError(str(exc)) from None
    if kind in change_answers.KINDS:
        try:
            return change_answers.act(ws, item, ans, environ=environ)
        except change_answers.AnswerError as exc:
            raise stages.StageError(str(exc)) from None
    if kind == "grouping-unsure":
        try:
            return group.answer_unsure(ws, item, ans)
        except (group.GroupingError, store.CaseError) as exc:
            raise stages.StageError(str(exc)) from None
    if kind in no_goal_answers.KINDS:
        try:
            return no_goal_answers.answer(ws, item, ans, environ=environ)
        except no_goal_answers.NoGoalError as exc:
            raise stages.StageError(str(exc)) from None
    if kind == "setup":
        return _setup_fixed(ws, item, ans, by=by, environ=environ)
    case = _case_of(ws, item)
    if kind == "blind-spot":
        key = next((b["key"] for b in case.get("blind_spots") or [] if b["item_id"] == iid),
                   None)
        if key is None:
            raise stages.StageError(f"finding {case['case_id']} did not ask item {iid}")
        stages.supply_value(ws, case["case_id"], key=key, choice=ans["choice"],
                            who=ans["who"], source=src, value=ans["value"],
                            note=ans["note"], item_id=iid, environ=environ)
        return f"{key}: {ans['choice']}" + (f" {ans['value']}" if ans["value"] else "")
    if kind == stages.TRY_AGAIN_KIND:
        key = next((b["key"] for b in case.get("blind_spots") or [] if b["item_id"] == iid),
                   None)
        if key is None:
            raise stages.StageError(f"finding {case['case_id']} did not ask item {iid}")
        res = stages.try_again(ws, case["case_id"], key=key, choice=ans["choice"],
                               who=ans["who"], source=src, value=ans["value"],
                               note=ans["note"], item_id=iid, tools=tools, environ=environ)
        return f"{key}: {ans['choice']}" + (f" {ans['value']}" if ans["value"] else "")
    if kind == "hand-score":
        c = stages.record_hand_score(ws, case["case_id"], who=ans["who"], source=src,
                                     item=iid, tools=tools, environ=environ)
        return f"hand-score {c['hand_score']['total']} of {c['hand_score']['max']}"
    if kind == "staleness":
        from ascender.cases import staleness
        res = staleness.choose(ws, case["case_id"], ans["choice"], who=ans["who"],
                               source=src, note=ans["note"], item=iid, tools=tools,
                               environ=environ)
        return f"{ans['choice']}" + (f" (new baseline {res['baseline']['snapshot_id']})"
                                     if res.get("baseline") else
                                     f" (new finding {res['new_case']})"
                                     if res.get("new_case") else "")
    if kind == "handoff":
        from ascender.cases import action
        res = action.choose(ws, case["case_id"], ans["choice"], who=ans["who"], source=src,
                            day=ans["value"], note=ans["note"], item=iid, tools=tools,
                            environ=environ)
        return (f"shipped; follow-up due {res['follow_up_on']}" if res["state"] == "shipped"
                else res["state"])
    if kind == "follow-up":
        from ascender.cases import action
        res = action.judge(ws, case["case_id"], ans["choice"], who=ans["who"],
                             source=src, day=ans["value"], note=ans["note"], item=iid,
                             tools=tools, environ=environ)
        return (f"check again on {res['on']}" if res["state"] == "check-again" else
                f"done ({res['outcome']})" + (f"; new finding {res['new_case']}"
                                              if res.get("new_case") else ""))
    if kind == "rung3-results":
        from ascender.cases import rung3
        if ans["choice"] == "ready":
            if not ans["value"]:
                raise stages.StageError("write `value:` with the results run folder")
            res = rung3.import_results(ws, case["case_id"], Path(ans["value"]),
                                       who=ans["who"], source=src, item=iid, tools=tools,
                                       environ=environ)
            g = res["gain"] if res["state"] == "imported" else {}
            return ("already imported" if res["state"] == "already" else
                    f"imported; sim2real {g.get('metric')} {g.get('stat')} "
                    + (f"{g['before']:.4g} -> {g['after']:.4g} ms" if g.get("change") is not None
                       else f"not measured: {g.get('why')}"))
        rung3.abandon(ws, case["case_id"], who=ans["who"], source=src, note=ans["note"],
                      item=iid, environ=environ)
        return "rung 3 results abandoned"
    raise stages.StageError(f"a {kind} item is answered in chat, with the command it names")


def _setup_fixed(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *, by: str,
                 environ: Optional[Mapping[str, str]] = None) -> str:
    """The owner says a setup fix is made: run the preflight again, in this
    session, as the owner's `fixed` for this item's ability only (which also
    ends a wait for it whose step saw the problem itself: preflight.lets_go).
    Every finding it lets go goes on. A finding still waiting: their `fixed`
    is kept on its wait (preflight.mark_owner_fixed), so a later preflight
    that says ready lets it go on, and this is refused, so the item waits.
    No finding waits for it any more: done."""
    from ascender import preflight
    choice = str(ans.get("choice") or "").strip()
    if choice != preflight.FIXED:
        raise stages.StageError(f"choice {choice!r}: write {preflight.FIXED}")
    need = str(item.get("need") or "")
    if need not in preflight.ABILITIES:
        raise stages.StageError(f"item {item['item_id']} names no ability Ascender checks")
    before = {c["case_id"] for c in preflight.waiting_cases(ws, need)}
    try:
        res = preflight.run(ws, by=f"{by} ({ans.get('who')} said it is fixed)",
                            environ=environ, keep=(str(item["item_id"]),), owner_need=need)
    except preflight.PreflightError as exc:
        raise stages.StageError(str(exc)) from None
    left = preflight.waiting_cases(ws, need)
    if left:
        w = left[0]["wait_setup"]
        ab = preflight.in_doc(res["doc"], need, w.get("token_env")) or {}
        preflight.mark_owner_fixed(ws, need, who=str(ans.get("who") or by),
                                   source=str(ans.get("source") or "inbox"),
                                   item_id=str(item["item_id"]))
        raise stages.StageError(
            f"the preflight, run in this session, still says {need} is not ready: "
            f"{ab.get('why') or 'it was not checked'}. Finding"
            f"{'s' if len(left) != 1 else ''} {', '.join(c['case_id'] for c in left)} still "
            f"wait{'s' if len(left) == 1 else ''}. Your `{preflight.FIXED}` is kept: if it "
            "was fixed only in the scheduled run's session, that run checks again and the "
            f"finding{'s go' if len(left) != 1 else ' goes'} on once its check says {need} "
            "is ready. Nothing else to do")
    n = len(before)
    if not n:
        return "no finding waits for it now; nothing to do"
    return (f"fixed: the preflight says {need} is ready; {n} finding"
            f"{'s go' if n != 1 else ' goes'} on")


def _code_review(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *, by: str) -> str:
    """The owner's answer to a code-diff review draft (Phase 5 recorded it;
    Phase 6 acts on it). noted: a note on each open case the review names.

    The review's own question (a commit it can't find: fetched, supplied or
    skip) goes to its prepare step, which prepares the review again at once
    with the answer and records it (codereview.answer_ask)."""
    from ascender import codereview
    if "noted" not in (item.get("choices") or []):
        try:
            return codereview.answer_ask(ws, item, ans, by=by)
        except codereview.ReviewError as exc:
            raise stages.StageError(str(exc)) from None
    refs = list(item.get("refs") or [])
    folder = Path(ws) / Path(str(refs[0])).parent if refs else None
    m = codereview._load(folder / codereview.MATERIAL_JSON) if folder else None
    if not m:
        raise stages.StageError("the review's material.json is missing")
    iid, choice = str(item["item_id"]), ans["choice"]
    q = store.LocalWorkQueue(ws)
    noted, closed = [], []
    for row in (m.get("cases") or {}).get("open") or []:
        try:
            case = q.get(row["case_id"])
        except store.CaseError:
            continue
        if case["status"] != "open":
            closed.append(case["case_id"])
            continue
        if choice == "noted":
            q.add_events(case["case_id"], [ledger.make(
                "note", who=ans["who"], source=str(ans.get("source") or "inbox"), cluster_id=case["cluster_id"],
                pool_id=case["pool_id"], case_id=case["case_id"], key=["code-review", iid],
                detail={"text": f"code review {folder.name} noted: see {refs[0]}",
                        "review": folder.name, "item_id": iid, "note": ans["note"]})])
            noted.append(case["case_id"])
    closed += [r["case_id"] for r in (m.get("cases") or {}).get("closed") or []]
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "code-review-answered", who=ans["who"], source=str(ans.get("source") or "inbox"), cluster_id=m["cluster_id"],
        pool_id=m["pool_id"], key=["answered", folder.name, iid, ans["answer_digest"]],
        snapshot_id=m.get("day"),
        detail={"review": folder.name, "item_id": iid, "choice": choice, "note": ans["note"],
                "noted_on": noted, "closed_cases_named": closed})])
    if choice == "noted":
        return (f"noted on {store.count_words(len(noted), 'finding')} in progress"
                + (f": {', '.join(noted)}" if noted else ""))
    if choice == "open-case":
        return ("recorded; start the finding in chat (`ascender ask ... --pool "
                f"{m['pool_id']}`), naming the review {folder.name}")
    return "recorded: ignored"


def _launch_study(ws: Path, case: Mapping[str, Any], prep: str,
                  appr: approvals_mod.LocalApprovals) -> Path:
    rows = case.get("studies") or []
    if len(rows) == 1:
        return Path(ws) / rows[0]["path"]
    for s in rows:
        try:
            appr.show(Path(ws) / s["path"], prep)
            return Path(ws) / s["path"]
        except tools_mod.ToolError:
            continue
    raise stages.StageError(f"no study of {case['case_id']} holds {prep}")


def _answer_digest(ws: Path, iid: str) -> Optional[str]:
    import hashlib
    p = inbox.answer_path(ws, iid)
    return "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def apply(ws: Path, *, by: str = "ascender inbox apply",
          tools: Optional[tools_mod.StudyTools] = None,
          appr: Optional[approvals_mod.LocalApprovals] = None,
          environ: Optional[Mapping[str, str]] = None,
          out: Callable[[str], None] = print) -> dict[str, list[str]]:
    ws = Path(ws)
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    appr = appr or approvals_mod.local(ws, tools, environ)
    done, left = [], []
    for it in inbox.walk(ws):
        if it["state"] != "answered":
            continue
        iid = str(it["item_id"])
        # Checked again, acted on and marked handled under the inbox lock,
        # so a chat answer or a second apply at the same time acts on it
        # once (issue #427).
        with inbox.locked(ws):
            if inbox.status(ws, it) != "answered":
                continue
            try:
                what = apply_one(ws, it, tools=tools, appr=appr, by=by, environ=environ)
            except (stages.StageError, approvals_mod.ApprovalError, inbox.InboxError,
                    tools_mod.ToolError, store.CaseError, unattended.Refused,
                    github.GitHubError, github.NotAllowed) as exc:
                left.append(f"{iid}: {exc}")
                out(f"left as it is: {iid} ({it.get('kind')}): {exc}")
                continue
            inbox.mark_handled(ws, iid, by=by, result=what,
                               answer_digest=_answer_digest(ws, iid))
        done.append(f"{iid}: {what}")
        out(f"done: {iid} ({it.get('kind')}): {what}")
    # Questions that wait on nobody now (answered in chat, a fetch the
    # checkout has, or flags a later grouping placed): closed, so they leave
    # the inbox.
    closed: list[str] = []
    for cid in sorted({str(it["case_id"]) for it in inbox.walk(ws)
                       if it["state"] == "open"
                       and it.get("kind") in ("blind-spot", stages.TRY_AGAIN_KIND)
                       and it.get("case_id")}):
        try:
            closed += stages.close_settled(ws, cid, by=by)
        except (store.CaseError, inbox.InboxError) as exc:
            out(f"left as it is: the questions of {cid}: {exc}")
    try:
        closed += group.close_settled_questions(ws, by=by)
    except (store.CaseError, inbox.InboxError, OSError, ValueError) as exc:
        out(f"left as it is: the grouping questions: {exc}")
    # Cards of done findings that can never work now (left open before
    # issue #37's fix, say): closed, with where to go next.
    try:
        closed += ended_cards.end_all(ws, by=by)
    except (store.CaseError, inbox.InboxError, OSError, ValueError) as exc:
        out(f"left as it is: the cards of done findings: {exc}")
    for c in closed:
        out(f"closed: {c}")
    if not done and not left and not closed:
        out("No answered inbox item waits.")
    return {"done": done, "left": left}


# --------------------------------------------------------------------------- #
# Answering live: in chat, or on the case page
# --------------------------------------------------------------------------- #

#: A go item's choices. `go` needs the item's short code in what the owner
#: typed; the others are a no and need no code.
GO_CHOICES = {"plan-approval": ("go", "rework", "deny"), "draft-approval": ("go", "no"),
              "launch-approval": ("go",), "issue-approval": ("go", "no"),
              "rung3-approval": ("go", "no"), "cluster-change": ("go", "no")}
#: Kinds `act` handles. Every other kind is answered with the command the
#: item names (a merge, a close, a goal...).
ANSWERABLE = tuple(GO_CHOICES) + ("code-review", "fact-approval", "rule-approval",
                                  "rule-promotion", "rule-change", "blind-spot", "try-again", "hand-score", "staleness",
                                  "handoff", "follow-up", "rung3-results", "setup",
                                  "grouping-unsure") + change_answers.KINDS + no_goal_answers.KINDS
MAX_TEXT = 2000


def choices_for(item: Mapping[str, Any]) -> list[str]:
    """The choices an answer to this item may make."""
    kind = item.get("kind")
    if kind in GO_CHOICES:
        return list(GO_CHOICES[kind])
    if kind == "grouping-unsure":
        return group.unsure_choices(item)
    return [str(c) for c in item.get("choices") or []]


def answer(ws: Path, iid: str, *, choice: str, who: str, source: str,
           note: Optional[str] = None, value: Optional[str] = None,
           quote: Optional[str] = None, by: Optional[str] = None,
           tools: Optional[tools_mod.StudyTools] = None,
           appr: Optional[approvals_mod.LocalApprovals] = None,
           environ: Optional[Mapping[str, str]] = None,
           seen: Optional[str] = None,
           digest: Optional[str] = None) -> dict[str, Any]:
    """The owner answers one open item now, in chat or on the case page,
    instead of writing its answer file. The same checks and the same code as
    `ascender inbox apply` (act), then an `inbox-answered` event and the
    item marked handled. Nothing is written in the answers folder.

    A go (`choice: go` on a go item) needs `quote`: what the owner typed,
    with the item's short code in it (groundwork checks it, and a go is used
    once). Any other answer may give `quote` too, and its event keeps the
    owner's words (issue #427). Refused when the unattended flag is set,
    before anything is read.

    On a `cluster-change` card, the agent may pass the short code itself
    with `digest` (issue #418): it must name the card's draft, and the
    owner's words (`quote`) must not be empty but need not hold the code.
    On every other go card the words still need the code, and `digest`
    changes nothing.

    `seen` is the item's digest as `ascender inbox show --json` gave it: an
    item whose file changed since then is refused, before anything is done
    (issue #427). From reading the item to marking it handled, the inbox
    lock is held (inbox.locked): a second answer to the same item waits,
    then finds it handled and is refused."""
    ws = Path(ws)
    if source not in ledger.LIVE_SOURCES:
        raise stages.StageError(f"a live answer comes from {ledger.LIVE_SOURCES}, not "
                                f"{source!r}; an answer file is read by `ascender inbox apply`")
    unattended.refuse_if_set(f"answering an inbox item ({source})", environ)
    who = str(who or "").strip()
    if not who or who.startswith("<") or "\n" in who:
        raise stages.StageError("say who chose: the person's name")
    if who.lower() in ledger.NOT_A_PERSON:
        raise stages.StageError(f"`{who}` is not a person")
    for name, text in (("note", note), ("value", value), ("quote", quote)):
        if text is not None and len(str(text)) > MAX_TEXT:
            raise stages.StageError(f"the {name} is over {MAX_TEXT} characters")
    note = (str(note).strip() or None) if note is not None else None
    value = (str(value).strip() or None) if value is not None else None
    # The item is checked, acted on and marked handled under the inbox lock,
    # so two processes answering it at once act on it once (issue #427).
    with inbox.locked(ws):
        item = inbox.find_item(ws, iid)
        if seen is not None and str(seen).strip() != inbox.item_digest(item):
            raise stages.StageError(f"item {iid} changed since it was shown; show it again "
                                    "(`ascender inbox show`) and ask the owner again")
        kind = item.get("kind")
        state = inbox.status(ws, item)
        if state == "handled":
            h = inbox.handled(ws).get(iid) or {}
            raise stages.StageError(f"item {iid} was already handled ({h.get('by')} at "
                                    f"{h.get('at')}: {h.get('result')})")
        if state == "answered":
            raise stages.StageError(f"item {iid} already has an answer file; run `ascender inbox "
                                    "apply` to act on it (or delete the file to answer here)")
        if kind not in ANSWERABLE:
            raise stages.StageError(f"a {kind} item is answered with the command it names, not "
                                    "here")
        choice = str(choice or "").strip()
        if kind in GO_CHOICES:
            choice = choice.lower()
        allowed = choices_for(item)
        if choice not in allowed:
            raise stages.StageError(f"choice {choice!r} is not one of {allowed}")
        is_go = kind in GO_CHOICES and choice == "go"
        code = str(item.get("short_code") or "")
        by_digest = is_go and kind == "cluster-change" and digest is not None
        if is_go:
            if not str(quote or "").strip():
                raise stages.StageError("a go needs what the owner typed"
                                        + ("" if by_digest else ", with the short code"))
            if not code:
                raise stages.StageError(f"item {iid} has no short code, so no go can name it")
            if by_digest:
                from ascender import cluster_change
                try:
                    cluster_change.check_digest(ws, item, digest)
                except cluster_change.ClusterChangeError as exc:
                    raise stages.StageError(str(exc)) from None
            elif code not in str(quote):
                raise stages.StageError(f"what was typed does not hold this item's short code "
                                        f"({code}); a go names it")
            if value is not None:
                raise stages.StageError("a go holds no value")
        elif quote is not None and not str(quote).strip():
            quote = None
        # The answer as answer-file lines (`item:` and `code:` too for a go),
        # read back by the one strict reader: the same rules as a file answer.
        lines = {"item": iid, "choice": choice, "code": code if is_go else None, "who": who,
                 "note": note, "value": value}
        try:
            text = inbox.render_answer(lines)
            fields = inbox.parse_answer(text)
            if is_go:
                inbox.check_answer(fields, iid=iid, code=code)
            else:
                inbox.check_who(fields.get("who"))
        except inbox.InboxError as exc:
            raise stages.StageError(f"the answer is refused: {exc}") from None
        quote_digest = ("sha256:" + hashlib.sha256(str(quote).encode("utf-8")).hexdigest()
                        if quote is not None else None)
        rec = {"item_id": iid, "kind": kind, "choice": choice, "who": who, "source": source,
               "note": note, "value": value, "quote_digest": quote_digest}
        ans_digest = "sha256:" + hashlib.sha256(json.dumps(rec, sort_keys=True).encode("utf-8")
                                                ).hexdigest()
        ans = dict(rec, case_id=item.get("case_id"), quote=quote, answer_digest=ans_digest,
                   fields=fields, by_digest=by_digest)
        tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
        appr = appr or approvals_mod.local(ws, tools, environ)
        by = by or f"ascender inbox answer ({source})"
        result = act(ws, item, ans, tools=tools, appr=appr, by=by, environ=environ)
        ledger.append(ledger.workspace_events(ws), [ledger.make(
            "inbox-answered", who=who, source=source,
            cluster_id=str(item.get("cluster_id") or ledger.CLUSTER),
            pool_id=str(item.get("pool_id") or ledger.CLUSTER),
            case_id=item.get("case_id"), key=["inbox-answered", iid, ans_digest],
            detail={"item_id": iid, "kind": kind, "choice": choice, "note": note,
                    "value": value, "quote": quote, "quote_digest": quote_digest,
                    "answer_digest": ans_digest, "answer": text.decode("utf-8"),
                    "result": result, "by": by})])
        if iid not in inbox.handled(ws):
            inbox.mark_handled(ws, iid, by=by, result=result, answer_digest=ans_digest)
        return {"item_id": iid, "kind": kind, "choice": choice, "who": who, "source": source,
                "result": result, "answer_digest": ans_digest}


# --------------------------------------------------------------------------- #
# Every approval and launch, for the start of each session
# --------------------------------------------------------------------------- #


def _when(at: Any) -> tuple[str, int]:
    """A time to sort by. Ascender writes whole seconds (`...:49Z`) and the
    runtime writes microseconds (`...:49.123456Z`), so as text the runtime's
    sorts first within a second. Compare the seconds, then the fraction."""
    text = str(at or "").rstrip("Z")
    whole, _, frac = text.partition(".")
    return whole, int((frac + "000000")[:6]) if frac.isdigit() else 0


_NO_RULE = {"rule_event": None, "rule_by": None, "rule_on_at": None}


def _rule_of(row: Mapping[str, Any]) -> dict[str, Any]:
    """The event that turned the standing rule on, for an approval under it
    (None for the owner's go)."""
    if row.get("source") != "standing-rule":
        return dict(_NO_RULE)
    return {k: row.get(k) for k in _NO_RULE}


#: Workspace events that record an approval under the standing rule: a
#: decision fact and a cleanly replayed sweep rule (ascender/knowledge.py,
#: ascender/rules/drafts.py).
_RULE_LEARNING = {"fact-approved": "decision fact", "rule-approved": "sweep rule"}
#: A row with no finding (a sweep rule is the cluster's, not one finding's).
NO_FINDING = "-"


def _rule_learning(ws: Path) -> list[dict[str, Any]]:
    """Facts and sweep rules approved under the standing rule, from the
    workspace's events (findings guide design, owner 2026-11-25: `ascender
    approvals` lists every approval the rule gives). Every such event is
    listed, also one that would not count (a forged one), so it is seen."""
    p = ledger.workspace_events(ws)
    if not p.is_file():
        return []
    out = []
    for e in ledger.read(p):
        if e.get("kind") not in _RULE_LEARNING or e.get("source") != "standing-rule":
            continue
        d = e.get("detail") or {}
        name = d.get("fact") or d.get("name")
        out.append({"case_id": str(d.get("case_id") or NO_FINDING),
                    "what": f"{_RULE_LEARNING[e['kind']]} {name}", "at": e.get("at"),
                    "who": e.get("who"), "source": e.get("source"), "short_code": None,
                    "item_id": None, "used_for": e["kind"], "launch": None,
                    **{k: d.get(k) for k in _NO_RULE}})
    return out


def _rule_captures(case_id: str, sp: Path, study: str) -> list[dict[str, Any]]:
    """Telemetry captures run under the standing rule in this study: each
    capture.json that names the rule (capture_prom.py writes it there; the
    capture knows no finding, so the study's finding is named here)."""
    out = []
    tel = sp / "telemetry"
    if tel.is_symlink() or not tel.is_dir():
        return out
    for cj in sorted(tel.glob("*/capture.json")):
        try:
            doc = json.loads(cj.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rule = doc.get("standing_rule") if isinstance(doc, dict) else None
        if not isinstance(rule, dict):
            continue
        out.append({"case_id": case_id, "what": f"telemetry capture {cj.parent.name}",
                    "at": doc.get("captured_at") or rule.get("rule_on_at"),
                    "who": rule.get("who"), "source": rule.get("source"), "short_code": None,
                    "item_id": None, "used_for": "capture", "study": study, "launch": None,
                    **{k: rule.get(k) for k in _NO_RULE}})
    return out


def listing(ws: Path, appr: approvals_mod.LocalApprovals) -> dict[str, Any]:
    ws = Path(ws)
    rows: list[dict[str, Any]] = []
    for c in store.LocalWorkQueue(ws).all():
        # Goes used before the runtime's go record began: their go-used
        # events (no go_id). A newer go is its row in the study's database.
        for e in store.LocalWorkQueue(ws).events(c["case_id"]):
            d = e.get("detail") or {}
            if e.get("kind") == "stale-choice" and e.get("source") == "standing-rule":
                rows.append({"case_id": c["case_id"],
                             "what": f"{d.get('choice')} after a change on "
                                     f"{', '.join(map(str, d.get('days') or []))}",
                             "at": e["at"], "who": e["who"], "source": e["source"],
                             "short_code": None, "item_id": d.get("item_id"),
                             "used_for": "stale-choice", "launch": None,
                             **{k: d.get(k) for k in _NO_RULE}})
                continue
            if e.get("kind") == "go-used" and not d.get("go_id"):
                rows.append({"case_id": c["case_id"], "what": d.get("kind"), "at": e["at"],
                             "who": e["who"], "source": e["source"],
                             "short_code": d.get("short_code"), "item_id": d.get("item_id"),
                             "used_for": d.get("for"), "launch": None, **_NO_RULE})
        for s in c.get("studies") or []:
            sp = ws / s["path"]
            rows += _rule_captures(c["case_id"], sp, s["path"])
            if not (sp / "study.json").is_file():
                continue
            for g in appr.goes(sp):
                if g["case_id"] != c["case_id"]:
                    continue
                rows.append({"case_id": c["case_id"], "what": g["kind"], "at": g["used_at"],
                             "who": g["who"], "source": g["source"],
                             "short_code": g["short_code"], "item_id": g["item_id"],
                             "used_for": g["action"], "go_id": g["go_id"],
                             "study": s["path"], "launch": None, **_rule_of(g)})
            for a in appr.launch_approvals(sp):
                rows.append({"case_id": c["case_id"], "what": f"launch ({a.get('capability')})",
                             "at": a["approved_at"], "who": a["who"], "source": a["source"],
                             "short_code": a["short_code"], "item_id": a.get("inbox_item"),
                             "prep_id": a["prep_id"], "study": s["path"],
                             "launch": ({"inv_id": a["invocation"], "state": a["state"],
                                         "at": a["used_at"],
                                         "unattended": a.get("launched_unattended")}
                                        if a.get("invocation") else None),
                             **_rule_of(a)})
    rows += _rule_learning(ws)
    rows.sort(key=lambda r: (_when(r["at"]), r["case_id"]))
    return {"approvals": rows,
            "launched_unattended": [r for r in rows if (r.get("launch") or {}).get("unattended")],
            "approved_not_launched": [r for r in rows if r.get("prep_id")
                                      and r.get("launch") is None]}


def lines(doc: Mapping[str, Any]) -> list[str]:
    out = []
    if not doc["approvals"]:
        return ["No approval in any finding yet."]
    for r in doc["approvals"]:
        code = f"  code {r['short_code']}" if r.get("short_code") else ""
        rule = (f", under the standing rule turned on by {r.get('rule_by')} on "
                f"{str(r.get('rule_on_at') or '')[:10]} (event {r['rule_event']})"
                if r.get("rule_event") else "")
        out.append(f"{r['at']}  {r['case_id']}  {r['what']}{code}  from "
                   f"{r['source']}  by {r['who']}{rule}")
        if r.get("launch"):
            l = r["launch"]
            out.append(f"    launched {l['at']} as {l['inv_id']} ({l['state']})"
                       + (f", WHILE UNATTENDED ({l['unattended']})" if l["unattended"] else ""))
        elif r.get("prep_id"):
            out.append("    approved, not launched yet")
        elif r.get("used_for"):
            out.append(f"    used for {r['used_for']}")
    if doc["launched_unattended"]:
        out.append(f"{len(doc['launched_unattended'])} launch(es) started while nobody was "
                   "there. Check each is a go you gave.")
    return out


def start_approved(ws: Path, *, by: str, appr: approvals_mod.LocalApprovals,
                   out: Callable[[str], None] = print) -> list[str]:
    """Launch every go already given that has not launched yet (Q4), and
    every launch approved under the standing rule that has not started (one
    simulator run at a time left it waiting). stages.launch re-checks the
    rule for those first."""
    started = []
    for r in listing(ws, appr)["approved_not_launched"]:
        try:
            stages.launch(ws, r["case_id"], r["prep_id"], by=by, appr=appr, study=r["study"])
        except (stages.StageError, approvals_mod.ApprovalError, tools_mod.ToolError) as exc:
            out(f"not launched: {r['case_id']} {r['prep_id']}: {exc}")
            continue
        started.append(f"{r['case_id']} {r['prep_id']}")
        out(f"launched: {r['case_id']} {r['prep_id']} (approved by {r['who']}, "
            f"{r['source']})")
    return started
