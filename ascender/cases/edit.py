"""The owner's choices on cases (plan Phase 3): merge, split, close, reopen,
naming a finding's goal, and a typed question (`ascender ask`).

Each is a human choice, so each:

- names who made it, and where (`chat`, `inbox`, or `ui` for the local
  case page; `ui` counts here only, never as a go or an approval),
- is written as an event in every case it touches,
- refuses in an unattended session (ascender.unattended).

Closing here is the owner's own call ("nothing to do" or "can't tell from
here"). From Phase 4 a case also closes after its verdict.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import inbox, ledger, unattended
from ascender.cases import ended_cards, main_goal, merge_offers, store

OWNER_CLOSE = ("nothing-to-do", "cant-tell")
#: A launch in these states may still be running (stages.IN_FLIGHT; kept
#: here so this module need not import the stage code).
IN_FLIGHT = ("accepted", "running", "cancel_requested", "recovery_required")
#: Where a case choice may come from: chat, an inbox answer, or the local
#: case page (`ui`).
CASE_SOURCES = ledger.HUMAN_SOURCES
#: The keys of the owner's answers to the pool twin's questions
#: (ascender.sim.twin.FACT_KEYS: twin:model, twin:chip, twin:fabric).
TWIN_KEY_PREFIX = "twin:"


class EditError(ValueError):
    pass


def _check(who: str, source: str, what: str, environ: Optional[Mapping[str, str]]) -> None:
    unattended.refuse_if_set(what, environ)
    if source not in CASE_SOURCES:
        raise EditError(f"{what}: source must be one of {CASE_SOURCES}")
    if not str(who or "").strip():
        raise EditError(f"{what}: say who made the choice (--who)")
    if str(who).strip().lower() in ledger.NOT_A_PERSON:
        raise EditError(f"{what}: name the person who chose, not {str(who).strip()!r}")


def _ev(kind: str, case: Mapping[str, Any], who: str, source: str, at: str,
        detail: Mapping[str, Any]) -> dict[str, Any]:
    return ledger.make(kind, who=who, source=source, cluster_id=case["cluster_id"],
                       pool_id=case["pool_id"], case_id=case["case_id"], detail=detail, at=at)


def merge(workspace: Path, keep_id: str, other_id: str, *, who: str, source: str, reason: str,
          duplicate: bool = False, at: Optional[str] = None,
          environ: Optional[Mapping[str, str]] = None,
          answering: Optional[str] = None) -> dict[str, Any]:
    """Move `other`'s signals into `keep` and close `other` as merged (or as
    a duplicate). Cases of two pools may be merged only this way, by the
    owner; each signal keeps its own pool.

    Each open merge card about `other` (with `keep` or any other finding)
    is marked handled, "not needed", so it leaves the inbox; the merged
    event lists them (merge_offers.end_settled). `answering`: the card
    being answered now, left for its caller to mark."""
    _check(who, source, "merging findings", environ)
    if keep_id == other_id:
        raise EditError("a finding cannot be merged into itself")
    if not str(reason or "").strip():
        raise EditError("merging findings: say why (--reason)")
    q = store.LocalWorkQueue(workspace)
    keep, other = q.get(keep_id), q.get(other_id)
    for c in (keep, other):
        if c["status"] != "open":
            raise EditError(f"finding {c['case_id']} is done; reopen it first")
    at = at or ledger.now_text()
    for s in other["signals"]:
        for d in s["days"]:
            store.add_signal(keep, {"fingerprint": s["fingerprint"], "key": s["key"],
                                    "key_text": s.get("key_text"), "source": s.get("source"),
                                    "what": s.get("what"), "pool_id": s.get("pool_id"),
                                    "title": s.get("title"), "snapshot_id": d,
                                    "level": (s.get("levels") or {}).get(d),
                                    "goals": s.get("goals") or []})
    keep["questions"] += [x for x in other.get("questions") or [] if x not in keep["questions"]]
    kept = _keep_twin_answers(keep, other)
    answered = _answer_kept_questions(keep, kept, other_id)
    if other["pool_id"] != keep["pool_id"]:
        keep["also_pools"] = sorted(set(keep.get("also_pools") or [])
                                    | {other["pool_id"], *(other.get("also_pools") or [])})
    keep["links"]["merged_from"].append(other_id)
    kind = "duplicate" if duplicate else "merged"
    store.mark_closed(other, {"as": kind, "reason": reason, "who": who, "source": source,
                              "at": at, "into": keep_id})
    other["links"]["merged_into"] = keep_id
    goal_ev = main_goal.refresh(keep, main_goal.Context(workspace), what=f"merged {other_id} in",
                                who=who, source=source, at=at)
    q.save(keep)
    q.save(other)
    ending = merge_offers.end_settled(workspace, by=f"ascender case merge ({source})",
                                      answering=answering, at=at)
    # The merged finding's own cards that can never work now (issue #37).
    dead = ended_cards.end(workspace, other, by=f"ascender case merge ({source})", at=at)
    # The kept finding's twin questions the copied answers settle: their
    # cards wait no more (#350).
    for b in answered:
        if not b.get("shared_with") \
                and inbox.status(workspace, {"item_id": b["item_id"]}) == "open":
            f = next(f for f in keep["supplied_facts"] if f.get("key") == b["key"])
            inbox.mark_handled(workspace, b["item_id"],
                               by=f"ascender case merge ({source}, {who})",
                               result=f"{b['key']}: {f.get('choice')}"
                                      + (f" {f['value']}" if f.get("value") else "")
                                      + f" (answered on finding {other_id})",
                               answer_digest=None, at=at)
    q.add_events(keep_id, ([goal_ev] if goal_ev else []) + [_ev(kind, keep, who, source, at,
                               {"from": other_id, "reason": reason,
                                "fingerprints": sorted(store.fingerprints(other)),
                                "ended_items": ending,
                                **({"kept_answers": kept} if kept else {}),
                                **({"answered_items": [b["item_id"] for b in answered]}
                                   if answered else {})})])
    q.add_events(other_id, [_ev(kind, other, who, source, at,
                                {"into": keep_id, "reason": reason,
                                 **({"ended_items": dead} if dead else {})})])
    return keep


def _keep_twin_answers(keep: dict[str, Any], other: Mapping[str, Any]) -> list[str]:
    """Copy `other`'s answers to the pool twin's questions (model, chip,
    fabric: keys `twin:*`) into `keep`, so a merge does not ask the owner
    again (#252, item 8). Only between findings of one pool, since they
    describe the pool, and only for a question `keep` has no answer to:
    `keep`'s own answer stands. Returns the keys copied."""
    if other["pool_id"] != keep["pool_id"]:
        return []
    have = {str(f.get("key")) for f in keep.get("supplied_facts") or []}
    copied: list[str] = []
    for f in other.get("supplied_facts") or []:
        key = str(f.get("key") or "")
        if key.startswith(TWIN_KEY_PREFIX) and key not in have:
            keep.setdefault("supplied_facts", []).append(dict(f, from_case=other["case_id"]))
            copied.append(key)
    return sorted(set(copied))


def _answer_kept_questions(keep: dict[str, Any], kept: Sequence[str],
                           other_id: str) -> list[dict[str, Any]]:
    """Mark `keep`'s open questions for the twin answers just copied in
    (`kept`) answered, naming the finding the answer came from, as
    `ascender case supply` would (#350). `keep` stops waiting when no
    question is left open. Returns the blind spots answered."""
    facts = {f.get("key"): f for f in keep.get("supplied_facts") or []}
    answered: list[dict[str, Any]] = []
    for b in keep.get("blind_spots") or []:
        if b.get("answered") or b.get("key") not in kept:
            continue
        f = facts[b["key"]]
        b["answered"] = {"choice": f.get("choice"), "who": f.get("who"),
                         "source": f.get("source"), "at": f.get("at"), "via": other_id}
        answered.append(b)
    if answered and keep.get("waiting") == "blind-spot" \
            and not any(not b.get("answered") for b in keep.get("blind_spots") or []):
        keep["waiting"] = None
    return answered


def split(workspace: Path, case_id: str, fingerprints: Sequence[str], *, cause_label: str,
          title: str, who: str, source: str, reason: str, at: Optional[str] = None,
          environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Move some of a case's signals into a new case of the same pool."""
    _check(who, source, "splitting a finding", environ)
    if not str(reason or "").strip():
        raise EditError("splitting a finding: say why (--reason)")
    q = store.LocalWorkQueue(workspace)
    case = q.get(case_id)
    if case["status"] != "open":
        raise EditError(f"finding {case_id} is done; reopen it first")
    have = store.fingerprints(case)
    move = list(dict.fromkeys(fingerprints))
    missing = [fp for fp in move if fp not in have]
    if missing:
        raise EditError(f"{case_id} has no flag {missing}")
    if not move or set(move) == have:
        raise EditError("a split moves some of the finding's flags, not none and not all")
    label = store.normalize_label(cause_label)
    at = at or ledger.now_text()
    snap = max(d for s in case["signals"] if s["fingerprint"] in move for d in s["days"])
    new = store.new_case(case_id=q.new_id(case["pool_id"], snap, label),
                         cluster_id=case["cluster_id"], pool_id=case["pool_id"],
                         namespace=case.get("namespace"), title=title, cause_label=label,
                         baseline=store.snapshot_baseline(workspace, snap),
                         goal={"goal_id": None, "priority": None,
                               "why": f"split from {case_id}; name its goal"},
                         opened_by=who, opened_from="split", at=at)
    new["signals"] = [s for s in case["signals"] if s["fingerprint"] in move]
    new["links"]["split_from"] = case_id
    case["signals"] = [s for s in case["signals"] if s["fingerprint"] not in move]
    case["links"]["split_into"].append(new["case_id"])
    ctx = main_goal.Context(workspace)
    main_goal.refresh(new, ctx, what=f"split from {case_id}", event=False)
    goal_ev = main_goal.refresh(case, ctx, what=f"split into {new['case_id']}", who=who,
                                source=source, at=at)
    q.save(new)
    q.save(case)
    q.add_events(case_id, ([goal_ev] if goal_ev else []) + [_ev(
        "split", case, who, source, at, {"into": new["case_id"], "fingerprints": move,
                                         "reason": reason})])
    q.add_events(new["case_id"], [_ev("split", new, who, source, at,
                                      {"from": case_id, "fingerprints": move,
                                       "reason": reason, "goal": new["goal"]["goal_id"]})])
    q.append_grouping(new["case_id"],
                      f"## {title}\n\nSplit from `{case_id}` by {who} ({source}) on {at[:10]}: "
                      f"{reason}\n")
    return new


#: How each owner close reads, in the text an ended item keeps.
CLOSE_WORDS = {"nothing-to-do": "nothing to do", "cant-tell": "can't tell from here"}


def close(workspace: Path, case_id: str, *, as_: str, reason: str, who: str, source: str,
          at: Optional[str] = None, environ: Optional[Mapping[str, str]] = None,
          end_items: bool = False) -> dict[str, Any]:
    """The owner closes a case as "nothing to do" or "can't tell from here".

    `end_items` (the page's "Not worth it", `--end-items`; findings guide
    design, owner 2026-11-25): also mark each of the case's inbox items
    that still waits on the owner (state open) as handled, "not needed".
    Else a dead go would still count as waiting on you on the map. An
    item already answered is left as it is: its answer is the owner's.
    The closed event lists the items ended. False (the default) leaves
    the case's other items as they are: either way, each card that can
    never work on a done finding (a go, a question about its steps) is
    marked handled, with words that say how it ended (issue #37,
    ended_cards.end), and listed in `ended_items` too.

    Either way, each open merge card about this finding is marked handled,
    "not needed" (it asks nothing once one of its findings is done); the
    closed event lists them as `ended_merge_cards`.

    With `end_items` it is refused while a launch of the case is in flight,
    as the page's "Not worth it" is (ui/actions._not_offered). Else the
    finding would end while its simulator run goes on, and that run's
    records would never be synced or collected (closed findings are not
    moved on). The chat guide runs this same command, so it gets the same
    refusal (findings guide design, owner 2026-11-25, step 5 review)."""
    _check(who, source, "ending a finding", environ)
    if as_ not in OWNER_CLOSE:
        raise EditError(f"end it as one of {OWNER_CLOSE}")
    if not str(reason or "").strip():
        raise EditError("ending a finding: say why (--reason); it keeps the loop from looking "
                        "again for nothing")
    q = store.LocalWorkQueue(workspace)
    case = q.get(case_id)
    if case["status"] != "open":
        raise EditError(f"finding {case_id} is already done")
    if end_items:
        busy = [str(l.get("inv_id")) for l in case.get("launches") or []
                if isinstance(l, Mapping) and l.get("state") in IN_FLIGHT]
        if busy:
            raise EditError(f"a test runs for this finding now ({', '.join(busy)}): stop it, "
                            "or wait for it to end")
    at = at or ledger.now_text()
    ending = _open_items(workspace, case_id) if end_items else []
    store.mark_closed(case, {"as": as_, "reason": reason, "who": who, "source": source,
                             "at": at})
    q.save(case)
    for iid in ending:
        inbox.mark_handled(workspace, iid, by=f"ascender case close ({source})",
                           result=f"not needed: {who} ended the finding as "
                                  f"{CLOSE_WORDS[as_]}", answer_digest=None, at=at)
    ending += ended_cards.end(workspace, case, by=f"ascender case close ({source})", at=at)
    offers = merge_offers.end_settled(workspace, by=f"ascender case close ({source})", at=at)
    detail: dict[str, Any] = {"as": as_, "reason": reason}
    if end_items or ending:
        detail["ended_items"] = ending
    if offers:
        detail["ended_merge_cards"] = offers
    q.add_events(case_id, [_ev("closed", case, who, source, at, detail)])
    return case


def _open_items(workspace: Path, case_id: str) -> list[str]:
    """The IDs of the inbox items that name this case and still wait on the
    owner (no answer file, not handled)."""
    return [str(it["item_id"]) for it in inbox.walk(workspace)
            if it["state"] == "open" and str(it.get("case_id") or "") == case_id]


def reopen(workspace: Path, case_id: str, *, reason: str, who: str, source: str,
           at: Optional[str] = None, environ: Optional[Mapping[str, str]] = None
           ) -> dict[str, Any]:
    _check(who, source, "reopening a finding", environ)
    if not str(reason or "").strip():
        raise EditError("reopening a finding: say why (--reason)")
    q = store.LocalWorkQueue(workspace)
    case = q.get(case_id)
    if case["status"] != "closed":
        raise EditError(f"finding {case_id} is still in progress")
    if (case.get("closed") or {}).get("as") in ("merged", "duplicate"):
        raise EditError(f"{case_id} was merged into {case['links'].get('merged_into')}; split "
                        "that finding instead")
    if (case.get("closed") or {}).get("as") == "replaced":
        raise EditError(f"{case_id} was replaced by {case['closed'].get('into')}, which holds "
                        "its question and flags; work on that finding instead")
    from ascender.cases import stages       # only here: the stage code loads the runtime
    at = at or ledger.now_text()
    was = case["closed"]
    case["status"], case["stage"] = "open", "open"
    case["closed"] = None
    # The old plan, answer and verdict go into case["rounds"], so it runs again.
    aside = stages.set_aside_round(workspace, case, why=reason, who=who, source=source, at=at)
    q.save(case)
    q.add_events(case_id, [_ev("reopened", case, who, source, at,
                               {"reason": reason, "was_closed": was})] + aside)
    return case


def name_goal(workspace: Path, case_id: str, goal: Optional[str], *, who: str, source: str,
              reason: str, at: Optional[str] = None,
              environ: Optional[Mapping[str, str]] = None, auto: bool = False
              ) -> dict[str, Any]:
    """The owner chooses a finding's main goal: one of its pool's goals in
    objective.yaml (#252, item 8; #489). It may change a goal already
    named. `auto` (no `goal`) hands the main goal back to the order
    ascender.cases.main_goal gives. Refused while the plan is approved:
    the main goal is locked to the goal the plan was made for, so the plan
    must go back first."""
    what = "choosing a finding's goal" if not auto else "handing a finding's goal back"
    _check(who, source, what, environ)
    if not str(reason or "").strip():
        raise EditError(f"{what}: say why (--reason)")
    if auto == (goal is not None):
        raise EditError(f"{what}: name a goal (--goal), or --auto, not both")
    ws = Path(workspace)
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    if case["status"] != "open":
        raise EditError(f"finding {case['case_id']} is done; reopen it first")
    locked, held = main_goal.locked_goal(case)
    if locked:
        raise EditError(f"finding {case['case_id']}'s plan is approved, so its main goal is "
                        f"locked to {held or 'none'}; send the plan back first")
    pool = str(case["pool_id"])
    goals = store.goal_priorities(ws).get(pool) or {}
    if not auto and goal not in goals:
        raise EditError(f"{goal!r} is not a goal of pool {pool} in objective.yaml"
                        + (f" (its goals: {', '.join(sorted(goals))})" if goals else ""))
    at = at or ledger.now_text()
    old = dict(case.get("goal") or {})
    ctx = main_goal.Context(ws)
    if auto:
        case["goal"] = dict(old, chosen=None, step=None)
    else:
        case["goal"] = {"goal_id": goal, "priority": goals[goal], "why": None, "step": "owner",
                        "chosen": {"who": who, "source": source, "at": at, "reason": reason}}
    main_goal.refresh(case, ctx, what="the owner's choice", event=False)
    new = case["goal"]
    q.save(case)
    q.add_events(case["case_id"], [_ev("goal-named", case, who, source, at,
                                       {"goal": new.get("goal_id"),
                                        "priority": new.get("priority"),
                                        "reason": reason, "was": old.get("goal_id"),
                                        "was_why": old.get("why"),
                                        **({"auto": True, "step": new.get("step")}
                                           if auto else {})})])
    text = (f"handed back to the order of goals by {who} ({source}) on {at[:10]}; it is now "
            f"`{new.get('goal_id') or 'none'}`" if auto else
            f"`{goal}` (objective.yaml, pool {pool}), chosen by {who} ({source}) on {at[:10]}"
            + (f" in place of `{old['goal_id']}`" if old.get("goal_id")
               and old.get("goal_id") != goal else ""))
    q.append_grouping(case["case_id"], f"## Goal named\n\n{text}: {reason}\n")
    return case


def ask(workspace: Path, question: str, *, pool_id: Optional[str], who: str, source: str,
        cause_label: Optional[str] = None, goal: Optional[str] = None,
        snapshot_id: Optional[str] = None, at: Optional[str] = None,
        environ: Optional[Mapping[str, str]] = None) -> tuple[dict[str, Any], bool]:
    """Open a case from a typed question: (case, opened). It has a cause label
    and no rule fingerprint. An open case of the same pool with the same
    label takes the question instead (opened is then False)."""
    from detectors.core import scope
    _check(who, source, "asking a question", environ)
    text = " ".join(str(question or "").split())
    if len(text) < 10:
        raise EditError("the question is too short to act on")
    ws = Path(workspace)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    if pool_id is None:
        if len(cluster.pools) != 1:
            raise EditError(f"say which pool the question is about (--pool; one of "
                            f"{cluster.pool_ids()})")
        pool_id = cluster.pools[0].id
    pool = cluster.pool(pool_id)
    label = store.normalize_label(cause_label or " ".join(text.split()[:8]))
    goals = store.goal_priorities(ws).get(pool_id) or {}
    if goal is not None and goal not in goals:
        raise EditError(f"{goal!r} is not a goal of pool {pool_id} in objective.yaml")
    at = at or ledger.now_text()
    q = store.LocalWorkQueue(ws)
    entry = {"text": text, "who": who, "source": source, "at": at}
    same = q.with_label(label, pool_id=pool_id, status="open")
    if same:
        case = same[0]
        if entry["text"] not in [x["text"] for x in case["questions"]]:
            case["questions"].append(entry)
            q.save(case)
        q.add_events(case["case_id"], [_ev("question", case, who, source, at,
                                           {"text": text, "how": "same cause label"})])
        return case, False
    snap = snapshot_id or _newest_snapshot(ws)
    case = store.new_case(
        case_id=q.new_id(pool_id, snap or at[:10], label), cluster_id=cluster.cluster_id,
        pool_id=pool_id, namespace=pool.namespace, title=text[:120], cause_label=label,
        baseline=(store.snapshot_baseline(ws, snap) if snap else
                  {"snapshot_id": None, "note": "no snapshot yet"}),
        goal=({"goal_id": goal, "priority": goals.get(goal), "why": None, "step": "owner",
               "chosen": {"who": who, "source": source, "at": at,
                          "reason": "named with the question"}} if goal else
              {"goal_id": None, "priority": None,
               "why": "not named when the question was asked"}),
        opened_by=who, opened_from="question", at=at)
    case["questions"].append(entry)
    q.save(case)
    q.add_events(case["case_id"], [_ev("opened", case, who, source, at,
                                       {"question": text, "cause_label": label,
                                        "goal": goal})])
    return case, True


def _newest_snapshot(ws: Path) -> Optional[str]:
    """The newest day folder with a verdict (snapshots/<day>/verdict/summary.json).
    The day is the folder above `verdict`; helper folders (`_backfill`, ...) are
    not days."""
    days = sorted(p.parent.parent.name
                  for p in (ws / "snapshots").glob("*/verdict/summary.json")
                  if not p.parent.parent.name.startswith("_"))
    return days[-1] if days else None
