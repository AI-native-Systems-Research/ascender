"""The owner's choice on a case paused as stale (plan Phase 5).

The change check pauses an open case when a config or code change touches
it (ascender.changes.stale). The owner then chooses, in chat

    ascender case stale <case> --choice <choice> --who <name> [--note ...]

or by answering the `staleness` inbox item (`ascender inbox apply`). Each
choice is a `stale-choice` event with who, when and where it came from, and
the pause record moves into the case's `stale_history`.

Which choices a finding may take depends on its stage
(ascender.changes.stale.choices_at; the item offers the same ones). Before
the study's answer is final (open, plan, plan review, run, draft answer):
close-resolved, re-baseline, keep-going. From verdict on the answer is
final, so a re-baseline would not run it again: keep-going, close-resolved,
new-finding. A choice the stage does not allow is refused, by `choose` and
by `recommend` alike, and the message names the ones it allows.

    close-resolved   the case closes as "resolved". Its checkouts are
                     removed when groundwork says that is safe. "resolved"
                     takes no repeats: if the symptoms come back, a new case
                     opens.
    re-baseline      the case's evidence is frozen again on the newest day
                     the pause names: a new `baseline` (that day's ID and
                     its snapshot.json fingerprint) and a `re-baselined`
                     event. The old baseline is kept in `baseline_history`.
                     No snapshot file is written or changed. A plan made on
                     the old evidence is drafted again: from plan review,
                     run or draft answer the case goes back to Plan, its
                     plan go and draft go are spent (kept in the plan's
                     history), and the study goes back to `planning`. A
                     commit the owner supplied for the old baseline is no
                     longer used for it. Refused at Verdict and later (the
                     study's answer is final) and while a launch is in
                     flight.
    keep-going       the pause ends and the case goes on from where it
                     paused, with the evidence as it was.
    new-finding      (verdict and later only) the case closes as "replaced",
                     its reason naming the new finding, and a new finding
                     opens on the newest snapshot (with a snapshot.json, on
                     or after the newest day the pause names). The new one
                     carries the old one's questions and flags, asks
                     whether the old final answer still holds, points at
                     that answer and the old finding's approved facts, and
                     the two are linked both ways in `links.related`.
                     Refused while a launch is in flight. Safe to run
                     twice: a new finding already opened for this pause is
                     used again.

A choice in chat refuses an unattended session. Nothing here launches or
stops anything.

**Ascender's recommendation** (owner, 2026-11-30: "dig first, then
recommend"). Before the owner is asked, the agent looks at what changed
and at the finding's flags on the newest day, and records its call:

    ascender case stale-recommend <case> --choice <choice> --because <why>
                                  [--evidence FILE ...]

That is a `stale-recommended` event (source `agent`) and the pause
record's `recommendation`; the page and the map show it beside the
question. It chooses nothing, with one exception: a `keep-going`
recommendation that the standing rule's check passes
(standing_rule.check_stale_keep_going: the rule covers the step, every
touching change touched it only by its part of the cluster, and every flag
is still seen on the newest day) is applied by Ascender itself, source
`standing-rule`, with the rule's record, and its inbox item is marked
is handled. It may run unattended. close-resolved, re-baseline and
new-finding always wait for the owner. A recommendation the finding's stage
does not allow (re-baseline at verdict, say) is refused.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import study_tools as tools_mod, inbox, ledger, standing_rule
from ascender.cases import stages, store
from ascender.changes import stale as stale_mod

CHOICES = tuple(c for c, _m in stale_mod.CHOICES)
NEW_FINDING = "new-finding"
#: Stages a re-baseline sends back to Plan (the plan was made on the old
#: evidence), and stages it leaves as they are (kept in ascender.changes.stale,
#: which the item is written from).
BACK_TO_PLAN = stale_mod.BACK_TO_PLAN
STAY = stale_mod.STAY
#: How a finding the new-finding choice ended is closed (store.CLOSED_AS).
REPLACED = "replaced"


def allowed(stage: Any) -> tuple[str, ...]:
    """The choices a finding paused at this stage may take."""
    return stale_mod.choices_at(stage)


def _check_allowed(case: Mapping[str, Any], choice: str) -> None:
    stage = case.get("stage")
    ok = allowed(stage)
    if choice in ok:
        return
    why = (f"its study's answer is final, so a {choice} would not run it again"
           if choice == "re-baseline" else
           "its study's answer is not final yet, so re-baseline instead"
           if choice == NEW_FINDING else f"{choice} is not offered there")
    raise stages.StageError(f"{case['case_id']} is at {stage}: {why}. The choices at "
                            f"{stage} are {', '.join(ok)}")


def _restore_waiting(ws: Path, case: dict[str, Any], was: Optional[str]) -> None:
    if was == "blind-spot" and not stages.open_blind_spots(ws, case):
        was = None
    if was == store.WAITING[0] and not case.get("rung3"):
        was = None          # a re-baseline dropped the rung 3 hand-off
    case["waiting"] = None if was == store.PAUSED_STALE else was


def choose(ws: Path, case_id: str, choice: str, *, who: str, source: str,
           note: Optional[str] = None, item: Optional[str] = None,
           tools: Optional[tools_mod.StudyTools] = None,
           environ: Optional[Mapping[str, str]] = None,
           at: Optional[str] = None) -> dict[str, Any]:
    """Apply the owner's choice. Returns {state, case, ...}."""
    stages._human(source, who, f"a choice on a stale finding ({choice})", environ)
    if choice not in CHOICES:
        raise stages.StageError(f"choice is one of {', '.join(CHOICES)}")
    who = str(who or "").strip()
    if not who:
        raise stages.StageError("say who chose (--who)")
    ws = Path(ws)
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    if case["status"] != "open":
        raise stages.StageError(f"finding {case_id} is done ({store.ended_words(case)})")
    rec = case.get("stale") or {}
    if case.get("waiting") != store.PAUSED_STALE or not rec or rec.get("choice"):
        raise stages.StageError(f"finding {case_id} is not paused as stale")
    if item is not None and item != rec.get("item_id"):
        raise stages.StageError(f"item {item} is not the one this pause asked "
                                f"({rec.get('item_id')})")
    _check_allowed(case, choice)
    return _apply(ws, q, case, rec, choice, who=who, source=source, note=note, item=item,
                  tools=tools, environ=environ, at=at)


def _apply(ws: Path, q: store.LocalWorkQueue, case: dict[str, Any], rec: dict[str, Any],
           choice: str, *, who: str, source: str, note: Optional[str], item: Optional[str],
           tools: Optional[tools_mod.StudyTools], environ: Optional[Mapping[str, str]],
           at: Optional[str], rule: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    case_id = case["case_id"]
    at = at or ledger.now_text()
    days = list(rec.get("days") or [])
    newest = max(days) if days else None
    out: dict[str, Any] = {"state": choice}
    # The new finding first: it is what the choice and the close name.
    new = {}
    if choice == NEW_FINDING:
        out["new_case"] = _new_finding(ws, q, case, rec, newest, who=who, source=source,
                                       at=at)
        new = {"new_case": out["new_case"]}
    decided = {"choice": choice, "who": who, "source": source, "at": at, "note": note,
               "item_id": item, **new, **({"rule": dict(rule)} if rule else {})}
    evs = [stages._ev("stale-choice", case, who=who, source=source, at=at,
                      key=["stale-choice", days[:1], choice],
                      detail={"choice": choice, "days": days, "stage": case.get("stage"),
                              "note": note, "item_id": item or rec.get("item_id"), **new,
                              **(dict(rule) if rule else {})})]

    if choice == "re-baseline":
        _rebaseline(ws, case, rec, newest, who=who, source=source, at=at, tools=tools,
                    environ=environ, evs=evs, out=out)

    rec["choice"] = decided
    case.setdefault("stale_history", []).append(rec)
    case["stale"] = None
    _restore_waiting(ws, case, rec.get("was_waiting"))
    q.save(case)
    q.add_events(case_id, evs)
    # The pause's own card first, with the choice: a close below ends the
    # finding's other open cards (ended_cards.end).
    if rec.get("item_id") and source in ledger.LIVE_SOURCES and rec["item_id"] not in inbox.handled(ws):
        inbox.mark_handled(ws, rec["item_id"], by=f"ascender case stale ({who}, {source})",
                           result=f"chosen in {source}: {choice}", answer_digest=None)
    if rule and rec.get("item_id") and inbox.status(ws, {"item_id": rec["item_id"]}) == "open":
        inbox.mark_handled(ws, rec["item_id"], by="ascender case stale-recommend",
                           result=f"Ascender chose {choice} under the standing rule: "
                                  f"{rule.get('because')}", answer_digest=None)
    if choice == "close-resolved":
        tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
        case = q.get(case_id)
        reason = note or f"resolved: a change on {', '.join(days)} fixed it (the owner's choice)"
        out["checkouts"] = stages._close(ws, case, as_="resolved", reason=reason, who=who,
                                         source=source, tools=tools, at=at)
    if choice == NEW_FINDING:
        tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
        case = q.get(case_id)
        reason = (f"replaced by new finding {out['new_case']}: a change on {', '.join(days)} "
                  "may have made its evidence stale, and its study's answer was final"
                  + (f" ({who}: {note})" if note else ""))
        out["checkouts"] = stages._close(ws, case, as_=REPLACED, reason=reason, who=who,
                                         source=source, tools=tools, at=at,
                                         into=out["new_case"])
    out["case"] = q.get(case_id)
    return out


# --------------------------------------------------------------------------- #
# Ascender's recommendation, and keep-going under the standing rule
# --------------------------------------------------------------------------- #

EVIDENCE_MAX = 12


def _signal_days(ws: Path) -> list[str]:
    d = Path(ws) / "signals"
    return sorted(p.stem for p in d.glob("*.json") if p.stem[:1].isdigit()) if d.is_dir() else []


def newest_look(ws: Path, case: Mapping[str, Any], rec: Mapping[str, Any]) -> dict[str, Any]:
    """The finding's flags on the newest day that has a flags file, on or
    after the newest day the pause names (ascender.changes.stale.symptoms)."""
    days = list(rec.get("days") or [])
    floor = max(days) if days else ""
    later = [d for d in _signal_days(ws) if d >= floor]
    day = later[-1] if later else (floor or None)
    if not day:
        return {"summary": "not known", "day": None, "signals": []}
    return stale_mod.symptoms(ws, case, day)


def _hits(rec: Mapping[str, Any]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for chk in rec.get("checks") or []:
        for h in chk.get("changes") or []:
            seen.setdefault(str(h.get("fingerprint")), dict(h))
    return list(seen.values())


def recommend(ws: Path, case_id: str, choice: str, *, because: str, by: str,
              evidence: Sequence[str] = (), tools: Optional[tools_mod.StudyTools] = None,
              environ: Optional[Mapping[str, str]] = None, at: Optional[str] = None
              ) -> dict[str, Any]:
    """Record Ascender's recommendation on a paused finding; apply a
    keep-going one when the standing rule's check passes. Returns {state:
    recommended|kept-going, grant: the rule's answer in words, look, case}."""
    if choice not in CHOICES:
        raise stages.StageError(f"choice is one of {', '.join(CHOICES)}")
    because = " ".join(str(because or "").split())
    if not because:
        raise stages.StageError("say why (--because): what you looked at, and what it showed")
    ws = Path(ws)
    ev_files = []
    for e in list(evidence)[:EVIDENCE_MAX]:
        rel = str(e).strip()
        p = (ws / rel).resolve()
        if not rel or not p.is_file() or ws.resolve() not in p.parents:
            raise stages.StageError(f"--evidence {rel!r} is not a file in the workspace")
        ev_files.append(p.relative_to(ws.resolve()).as_posix())
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    if case["status"] != "open":
        raise stages.StageError(f"finding {case_id} is done ({store.ended_words(case)})")
    rec = case.get("stale") or {}
    if case.get("waiting") != store.PAUSED_STALE or not rec or rec.get("choice"):
        raise stages.StageError(f"finding {case_id} is not paused as stale")
    _check_allowed(case, choice)
    at = at or ledger.now_text()
    look = newest_look(ws, case, rec)
    hits = _hits(rec)
    grant = standing_rule.check_stale_keep_going(
        ws, recommended=choice, hits=hits, seen=[r.get("seen") for r in look["signals"]],
        day=look.get("day"), turned_off=[r.get("rule_off") for r in look["signals"]])
    reading = _reading(choice, hits, look)
    answered = bool(rec.get("item_id")) and \
        inbox.status(ws, {"item_id": rec["item_id"]}) == "answered"
    # The whole answer, kept beside the one line (issue #36): which step,
    # which checks passed, which one said no. None when the rule is not the
    # reason (your answer is in), or it approves.
    why_doc: Optional[dict[str, Any]] = None
    if answered:
        why_asks = "your answer is in; Ascender acts on it, not on its own call"
    elif choice != "keep-going":
        why_asks = f"{LABEL[choice]} is always your choice"
        why_doc = standing_rule.never(choice, standing_rule.NEVER_WHAT[choice]).explain()
    else:
        why_asks = None if grant.ok else grant.why
        why_doc = None if grant.ok else grant.explain()
    # With the rule not covering the step (off, say), its own answer says
    # only that; the step's conditions, worked out all the same, say which
    # one failed (issue #148). Never an approval.
    read_doc = (reading.explain(rule_why=grant.why)
                if choice == "keep-going" and not answered and not grant.ok
                and grant.gate != standing_rule.CHECK else None)
    rec["recommendation"] = {"choice": choice, "because": because, "evidence": ev_files,
                             "by": by, "at": at, "item_id": rec.get("item_id"),
                             "look": {"day": look.get("day"), "summary": look.get("summary")},
                             "changes": sorted(str(h.get("fingerprint")) for h in hits),
                             "asks_you_because": why_asks, "why_asks": why_doc,
                             "reading": read_doc}
    q.save(case)
    q.add_events(case_id, [stages._ev(
        "stale-recommended", case, who=by, source="agent", at=at,
        key=["stale-recommended", (rec.get("days") or [None])[:1], choice, because],
        detail={"choice": choice, "because": because, "evidence": ev_files,
                "item_id": rec.get("item_id"), "look": rec["recommendation"]["look"],
                "rule": grant.text(), "why_asks": why_doc})])
    if why_doc is not None and not answered:
        _item_with_why(ws, case, rec, why_doc
                       if standing_rule.why_parts(why_doc) or not read_doc else read_doc)
    out = {"state": "recommended", "grant": grant.text(), "asks_you_because": why_asks,
           "why_asks": why_doc, "look": look}
    if choice == "keep-going" and grant.ok and not answered:
        res = _apply(ws, q, q.get(case_id), dict(rec), "keep-going", who=standing_rule.WHO,
                     source=standing_rule.SOURCE, note=because, item=rec.get("item_id"),
                     tools=tools, environ=environ, at=at,
                     rule=dict(grant.record(), because=because))
        out.update(state="kept-going", case=res["case"])
        return out
    out["case"] = q.get(case_id)
    return out


def _reading(choice: str, hits: Sequence[Mapping[str, Any]], look: Mapping[str, Any]
             ) -> standing_rule.Reading:
    """The keep-going step's conditions for this pause, whether the rule is
    on or not (standing_rule.read_stale_keep_going). Never an approval."""
    rows = list(look.get("signals") or [])
    return standing_rule.read_stale_keep_going(
        recommended=choice, hits=hits, seen=[r.get("seen") for r in rows],
        day=look.get("day"), turned_off=[r.get("rule_off") for r in rows])


def keep_going_reading(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """For the guide (issue #148): Ascender's saved recommendation on this
    paused finding, and the keep-going step's conditions as they are now,
    read from the files (the pause record, the newest flags). Reads only.

    {"recommendation": the saved one or None, "reading": Reading or None,
    "changed": why the saved one no longer fits this pause, or None}.
    None when the finding is not paused by a change. The reading is worked
    out for the saved choice (keep-going's own conditions, its first being
    that Ascender recommends keep-going), and is None with no saved one.
    `changed`: a change touched the finding after Ascender looked, or the
    saved one names another item than the pause's. A recommendation saved
    before it kept the changes it saw can't be told: not known counts as
    changed."""
    rec = case.get("stale") or {}
    if case.get("waiting") != store.PAUSED_STALE or not rec or rec.get("choice"):
        return None
    saved = rec.get("recommendation")
    if not isinstance(saved, Mapping) or saved.get("choice") not in CHOICES:
        return {"recommendation": None, "reading": None, "changed": None}
    hits = _hits(rec)
    changed = None
    if saved.get("item_id") != rec.get("item_id"):
        changed = (f"it was made for item {saved.get('item_id')}, not this pause's "
                   f"({rec.get('item_id')})")
    elif not isinstance(saved.get("changes"), list):
        changed = "it does not say which changes it looked at, so whether one came since is " \
                  "not known"
    elif sorted(str(h.get("fingerprint")) for h in hits) != sorted(map(str, saved["changes"])):
        changed = "a change touched the finding after Ascender looked"
    return {"recommendation": dict(saved), "changed": changed,
            "reading": _reading(str(saved["choice"]), hits, newest_look(ws, case, rec))}


def _item_with_why(ws: Path, case: Mapping[str, Any], rec: Mapping[str, Any],
                   why_doc: Mapping[str, Any]) -> None:
    """Write the pause's inbox item again with the "Why this asks you"
    block (issue #36), while it still waits on the owner. The item is not a
    go, so it may be written again (inbox.write_item `replace`); one the
    owner answered, or one that is gone, is left as it is."""
    checks = rec.get("checks") or []
    iid = rec.get("item_id")
    if not checks or not iid:
        return
    first = checks[0]
    day = str(first.get("day") or (rec.get("days") or [""])[0])
    it = stale_mod.item(dict(first, case_id=case["case_id"]), day,
                        why=standing_rule.why_lines(why_doc))
    if inbox.item_id(day, it["kind"], it["key"]) != iid or \
            not (inbox.inbox_dir(ws) / f"{iid}.md").is_file():
        return
    inbox.write_item(ws, day=day, kind=it["kind"], key=it["key"], title=it["title"],
                     body=it["body"], choices=it["choices"], cluster_id=it["cluster_id"],
                     pool_id=it["pool_id"], case_id=it.get("case_id"),
                     refs=it.get("refs") or (), created_by=stale_mod.WHO, replace=True)


#: Each choice, as a recommendation's words say it.
LABEL = {"close-resolved": "ending it as resolved", "re-baseline": "starting it again on the "
         "new evidence", "keep-going": "going on as it was",
         NEW_FINDING: "ending it and opening a new finding on the new evidence"}


def _busy(case: Mapping[str, Any]) -> list[str]:
    """The finding's launches that may still be running."""
    return [str(l.get("inv_id")) for l in case.get("launches") or []
            if isinstance(l, Mapping) and l.get("state") in stages.IN_FLIGHT]


# --------------------------------------------------------------------------- #
# new-finding: end this one, open a new one on the newest snapshot
# --------------------------------------------------------------------------- #

#: Where a finding the new-finding choice opened came from (case.json's
#: opened_from).
OPENED_FROM = "stale"


def newest_snapshot(ws: Path, floor: Optional[str]) -> Optional[str]:
    """The newest snapshot day with a snapshot.json, on or after `floor`."""
    root = Path(ws) / "snapshots"
    days = sorted(p.parent.name for p in root.glob("*/snapshot.json")
                  if p.parent.name[:1].isdigit())
    later = [d for d in days if not floor or d >= floor]
    return later[-1] if later else None


def approved_facts(ws: Path, case_id: str) -> list[str]:
    """The knowledge facts drafted for this finding that are approved and
    given out (ascender.knowledge): their workspace paths."""
    from ascender import knowledge
    drafted = {str((e.get("detail") or {}).get("fact"))
               for e in ledger.read(ledger.workspace_events(ws))
               if e.get("kind") == "fact-drafted"
               and (e.get("detail") or {}).get("case_id") == case_id}
    return [r["path"] for r in knowledge.read_all(ws) if r["given"] and r["path"] in drafted]


def _opened_for(q: store.LocalWorkQueue, case_id: str, days: Sequence[str]) -> Optional[str]:
    """The finding a new-finding choice on this pause already opened."""
    for c in q.all():
        if c.get("opened_from") != OPENED_FROM:
            continue
        for r in (c.get("links") or {}).get("related") or []:
            if isinstance(r, Mapping) and r.get("case_id") == case_id \
                    and list(r.get("pause_days") or []) == list(days):
                return str(c["case_id"])
    return None


def _new_finding(ws: Path, q: store.LocalWorkQueue, case: dict[str, Any],
                 rec: Mapping[str, Any], newest: Optional[str], *, who: str, source: str,
                 at: str) -> str:
    """Open the new finding and link `case` to it (the caller saves `case`).
    Returns the new finding's ID."""
    cid = case["case_id"]
    busy = _busy(case)
    if busy:
        raise stages.StageError(f"{cid} has a launch in flight ({', '.join(busy)}); end it "
                                "after the launch ends (`ascender case sync`), or keep going")
    days = list(rec.get("days") or [])
    old = _opened_for(q, cid, days)
    if old is None:
        day = newest_snapshot(ws, newest)
        if not day:
            raise stages.StageError(f"no snapshot on or after {newest or 'the pause'} has a "
                                    "snapshot.json to open the new finding on")
        old = _open_new(ws, q, case, rec, day, days, who=who, source=source, at=at)
    link = {"case_id": old, "why": "replaced by it: a change made this finding's evidence "
            "stale after its answer was final, so it was opened again on newer data"}
    if not any(isinstance(r, Mapping) and r.get("case_id") == old
               for r in case["links"]["related"]):
        case["links"]["related"].append(link)
    return old


def _open_new(ws: Path, q: store.LocalWorkQueue, case: Mapping[str, Any],
              rec: Mapping[str, Any], day: str, days: Sequence[str], *, who: str,
              source: str, at: str) -> str:
    import copy
    cid = case["case_id"]
    answer = (case.get("answer") or {}).get("file")
    facts = approved_facts(ws, cid)
    base = (case.get("baseline") or {}).get("snapshot_id")
    changes = "; ".join(str(h.get("title") or h.get("fingerprint")) for h in _hits(rec))
    new = store.new_case(
        case_id=q.new_id(case["pool_id"], day, case["cause_label"]),
        cluster_id=case["cluster_id"], pool_id=case["pool_id"],
        namespace=case.get("namespace"), title=str(case.get("title") or cid)[:120],
        cause_label=case["cause_label"], baseline=store.snapshot_baseline(ws, day),
        goal=dict(case.get("goal") or {}), opened_by=who, opened_from=OPENED_FROM, at=at)
    nid = new["case_id"]
    new["also_pools"] = list(case.get("also_pools") or [])
    # Its flags, so later sightings come to this finding (grouping takes the
    # open one first).
    new["signals"] = copy.deepcopy(list(case.get("signals") or []))
    new["questions"] = copy.deepcopy(list(case.get("questions") or []))
    new["questions"].append({
        "text": f"Does the final answer of finding {cid} still hold on the {day} data? It "
                f"was made on the {base or 'unknown'} data "
                f"({answer or 'no answer file recorded'}); a change on {', '.join(days)} may "
                f"have made it stale: {changes or 'the changes are in its pause record'}.",
        "who": who, "source": source, "at": at})
    new["links"]["related"].append({
        "case_id": cid, "why": "opened again on newer data: a change made that finding's "
        "evidence stale after its answer was final", "answer": answer, "facts": facts,
        "baseline_day": base, "pause_days": list(days)})
    q.save(new)
    q.add_events(nid, [stages._ev("opened", new, who=who, source=source, at=at,
                                  key=["stale-new-finding", cid, list(days)],
                                  detail={"from_case": cid, "cause_label": new["cause_label"],
                                          "day": day, "answer": answer, "facts": facts,
                                          "changes": changes})])
    lines = [f"## Opened again from `{cid}`", "",
             f"Finding `{cid}` reached {case.get('stage')} on the {base} data. A change on "
             f"{', '.join(days)} may have made that evidence stale ({changes}), and its "
             f"study's answer was final, so {who} ({source}) ended it on {at[:10]} and "
             f"opened this one on the {day} data.", "",
             f"- Its final answer: `{answer}`" if answer else
             "- Its final answer: none recorded", ]
    lines += [f"- An approved fact: `{f}`" for f in facts] or \
        ["- Approved facts drafted for it: none"]
    lines += ["", "Start from that answer: check whether it still holds on the new data."]
    q.append_grouping(nid, "\n".join(lines) + "\n")
    return nid


def _rebaseline(ws: Path, case: dict[str, Any], rec: Mapping[str, Any], day: Optional[str], *,
                who: str, source: str, at: str, tools: Optional[tools_mod.StudyTools],
                environ: Optional[Mapping[str, str]], evs: list, out: dict) -> None:
    cid = case["case_id"]
    stage = case.get("stage")
    _check_allowed(case, "re-baseline")
    busy = _busy(case)
    if busy:
        raise stages.StageError(f"{cid} has a launch in flight ({', '.join(map(str, busy))}); "
                                "re-baseline after it ends (`ascender case sync`), or keep going")
    if not day:
        raise stages.StageError(f"{cid}: the pause names no day to re-baseline on")
    new = store.snapshot_baseline(ws, day)
    if new.get("snapshot_json_sha256") is None:
        raise stages.StageError(f"snapshots/{day} has no snapshot.json to freeze the evidence on")
    old = dict(case.get("baseline") or {})
    case.setdefault("baseline_history", []).append(
        dict(old, replaced_at=at, replaced_by=who, replaced_from=source, replaced_with=day))
    case["baseline"] = new
    evs.append(stages._ev("re-baselined", case, who=who, source=source, at=at,
                          key=["re-baselined", old.get("snapshot_id"), day],
                          detail={"from": old, "to": new, "stage": stage}))
    # A commit the owner supplied was for the old baseline day.
    for f in case.get("supplied_facts") or []:
        if str(f.get("key") or "").startswith("commit:") and not f.get("for_baseline_before"):
            f["for_baseline_before"] = day
    out["baseline"] = new
    if stage not in BACK_TO_PLAN:
        return
    plan = dict(case.get("plan") or {})
    spent = [plan.get("item_id")] if plan.get("item_id") else []
    draft = case.get("draft")
    if draft and draft.get("item_id"):
        spent.append(draft["item_id"])
    for iid in spent:
        stages._supersede(ws, iid, by=f"ascender case stale ({who})",
                          result=f"spent: the finding was re-baselined on {day}")
    hist = list(plan.get("history") or [])
    # The study is used again: its approved plan's copy is kept, never
    # written over by the next go (stages.set_copy_aside).
    approved = stages.set_copy_aside(ws, plan.get("approved"),
                                     f"plan.approved-rebaselined-{day}")
    if plan.get("sha256"):
        hist.append({"sha256": plan["sha256"], "item_id": plan.get("item_id"),
                     "approved": approved, "draft": draft,
                     "dropped": f"re-baselined on {day}"})
    case["plan"] = {"history": hist} if hist else None
    case["draft"] = None
    r3 = case.get("rung3")
    if r3 and not r3.get("imported") and not r3.get("ended"):
        # Phase 7: a hand-off made on the old evidence ends with it.
        why = f"re-baselined on {day}: the hand-off was made on the old evidence"
        for iid in (r3.get("item_id"), r3.get("results_item")):
            if iid:
                stages._supersede(ws, iid, by=f"ascender case stale ({who})",
                                  result=f"spent: {why}")
        r3["ended"] = {"as": "rung3-abandoned", "who": who, "source": source, "at": at,
                       "note": why, "item_id": None}
        evs.append(stages._ev("rung3-abandoned", case, who=who, source=source, at=at,
                              key=["rung3-abandoned", r3.get("sha256"), day],
                              detail={"sha256": r3.get("sha256"), "note": why}))
        case.setdefault("rung3_history", []).append(r3)
        case["rung3"] = None
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    for s in case.get("studies") or []:
        sp = Path(ws) / s["path"]
        st = stages._study_state(tools, sp).get("state")
        if st in ("running", "draft_review"):
            tools.set_study_state(sp, "planning", by=who,
                               reason=f"re-baselined on {day}: plan again from the new evidence")
    ev = stages._stage(ws, case, "plan", by=who, source=source, at=at,
                       why=f"re-baselined on {day}: the plan is drafted again")
    if ev:
        evs.append(ev)
