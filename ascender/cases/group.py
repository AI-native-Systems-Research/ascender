"""From signals to cases (plan Phase 3).

**The tick's part** (`triage`): for each signal of the day, by its exact
fingerprint:

1. It is in one open case: attach it there (an `attached` event).
2. It is in several open cases: the loop is not sure; an inbox item asks,
   and the signal waits.
3. It is in a closed case that ended "nothing to do" or "can't tell from
   here": it is a repeat. It is recorded on that case and nothing opens. A
   closed case reopens only by a change signal (Phase 5) or the owner.
4. Otherwise it waits for grouping in `signals/pending.json`. A watch-only
   signal never waits: it is recorded in the day's signals file and opens
   nothing. Nor does a traffic shape change (#493): a traffic change is a
   cause, not a problem, so alone it is a notice, recorded in the day's
   signals file and shown on the pool's page. A finding of its days gets it
   as a traffic lead, by date (sim/capacity.py `traffic_changes`). Growth
   (a request rate above its normal, `sim/growth.py is_growth`) still waits, and
   opens a finding with the "load xk" lead. A flag that links only to waste
   (ascender.cases.no_goal, #494) is recorded like a watch-only one in a
   pool whose waste is `off`; in a pool with no waste key it waits, and one
   inbox question per pool asks whether waste is a goal there.

**The grouping** (`apply`): the agent reads the waiting signals, follows
the grouping playbook (references/grouping.md), and writes a grouping file
(`draft` writes one to start from, one group per signal). `apply` checks it
and, for each group:

- shares a fingerprint or the cause label with an open case of the same
  pool: attached to it;
- its cause label matches an open case of another pool: never attached. A
  new case opens and an inbox item offers a recorded merge;
- its cause label matches a closed "nothing to do" or "can't tell" case of
  the same pool: a repeat, nothing opens;
- otherwise a new case opens, frozen on the group's newest snapshot.

Each group is one pool: numbers are never put together across pools. A
group whose flags link no goal says why in `no_goal` (monitoring-gap or
no-effect; ascender.cases.no_goal): a no-effect finding opens with one
inbox question. A group the agent is not sure of (`unsure:`) waits, and an inbox item asks.
Every attach, repeat and open is an event. Running either step twice does
nothing new.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import yaml

from ascender import inbox, ledger, signals as sigmod
from ascender.cases import main_goal, no_goal, store
from detectors.core import files

PENDING = "pending.json"
GROUPING_SCHEMA = "grouping/1"


class GroupingError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Waiting signals
# --------------------------------------------------------------------------- #


def pending_path(workspace: Path) -> Path:
    return Path(workspace) / sigmod.SIGNALS_DIR / PENDING


def read_pending(workspace: Path) -> dict[str, dict[str, Any]]:
    p = pending_path(workspace)
    if not p.is_file():
        return {}
    return dict(json.loads(p.read_text(encoding="utf-8")).get("signals") or {})


def write_pending(workspace: Path, pending: Mapping[str, Any]) -> Path:
    doc = {"schema": "pending/1", "signals": dict(sorted(pending.items()))}
    p = pending_path(workspace)
    text = json.dumps(doc, indent=1, sort_keys=True) + "\n"
    if p.is_file() and p.read_text(encoding="utf-8") == text:
        return p
    return files.atomic_write_text(p, text)


def _add_pending(pending: dict[str, Any], sig: Mapping[str, Any]) -> None:
    fp = sig["fingerprint"]
    day = str(sig["snapshot_id"])
    old = pending.get(fp)
    days = sorted(set((old or {}).get("days") or []) | {day})
    newest = sig if old is None or day >= old["signal"]["snapshot_id"] else old["signal"]
    # Each day's own level (issue #244): `signal` is only the newest sighting.
    levels = dict((old or {}).get("levels") or {}, **{day: sig.get("level")})
    pending[fp] = {"signal": dict(newest), "days": days, "levels": levels,
                   "first_seen": days[0], "last_seen": days[-1]}


def _pending_sighting(ws: Path, row: Mapping[str, Any], day: str,
                      read: dict[str, Optional[dict[str, Any]]]) -> dict[str, Any]:
    """The waiting flag as it was seen on `day`, with that day's level. A
    row written before rows kept their levels takes it from the day's
    signal file; `read` caches those files."""
    sig = dict(row["signal"], snapshot_id=day)
    levels = row.get("levels") or {}
    if day in levels:
        sig["level"] = levels[day]
        return sig
    if day not in read:
        read[day] = sigmod.read(ws, day)
    got = sigmod.by_fingerprint((read[day] or {}).get("signals") or []).get(sig["fingerprint"])
    if got is not None:
        sig["level"] = got.get("level")
    return sig


# --------------------------------------------------------------------------- #
# The tick's part
# --------------------------------------------------------------------------- #


def _event(kind: str, case: Mapping[str, Any], *, source: str, who: str, key: Any,
           detail: Mapping[str, Any], snapshot_id: Optional[str] = None,
           at: Optional[str] = None) -> dict[str, Any]:
    return ledger.make(kind, who=who, source=source, cluster_id=case["cluster_id"],
                       pool_id=case["pool_id"], case_id=case["case_id"], key=key,
                       detail=detail, snapshot_id=snapshot_id, at=at)


def _follow_merges(q: store.LocalWorkQueue, case: dict[str, Any]) -> dict[str, Any]:
    seen = set()
    while case["status"] == "closed" and (case.get("links") or {}).get("merged_into") \
            and case["case_id"] not in seen:
        seen.add(case["case_id"])
        case = q.get(case["links"]["merged_into"])
    return case


def triage(workspace: Path, day_doc: Mapping[str, Any], *, at: Optional[str] = None,
           queue: Optional[Any] = None) -> dict[str, Any]:
    """Attach, repeat or wait, for every signal of one day. Returns what was
    done. `queue`: the work queue seam (default: the local one)."""
    from ascender.seams import work_queue
    ws = Path(workspace)
    q = queue or work_queue.local(ws)
    pending = read_pending(ws)
    from ascender.sim import growth
    out: dict[str, Any] = {"attached": [], "repeats": [], "waiting": [], "watch_only": [],
                           "notices": [], "unsure": [], "inbox": []}
    snap = str(day_doc["snapshot_id"])
    ctx = main_goal.Context(ws)
    waste = no_goal.pool_waste(ws)
    for fp, row in list(pending.items()):
        if waste.get(str(row["signal"].get("pool_id"))) == "off" \
                and no_goal.waste_only(row["signal"], ctx):
            pending.pop(fp)             # waste was turned off: it opens nothing
            out["watch_only"].append(fp)
    for sig in day_doc.get("signals") or []:
        fp = sig["fingerprint"]
        open_ = q.with_fingerprint(fp, status="open")
        if not open_:
            # A case merged into another counts as the one it went into.
            merged = [_follow_merges(q, c) for c in q.with_fingerprint(fp, status="closed")
                      if (c.get("closed") or {}).get("as") in ("merged", "duplicate")]
            open_ = [c for c in merged if c["status"] == "open"]
            open_ = list({c["case_id"]: c for c in open_}.values())
        if len(open_) == 1:
            case = open_[0]
            pending.pop(fp, None)
            out["attached"].append((case["case_id"], fp))
            if not store.add_signal(case, sig):
                continue            # this day is already on the case: nothing new
            q.save(case)
            q.add_events(case["case_id"], [_event(
                "attached", case, source="tick", who="ascender tick", key=[fp, snap],
                snapshot_id=snap, at=at,
                detail={"fingerprint": fp, "key_text": sig.get("key_text"),
                        "level": sig.get("level"), "how": "same fingerprint"})])
            continue
        if len(open_) > 1:
            ids = sorted(c["case_id"] for c in open_)
            path, _ = inbox.write_item(
                ws, day=snap, kind="which-case", key=[fp, ids],
                title=f"Which finding should flag {fp} join?",
                body=(f"The flag `{sig.get('key_text')}` (level {sig.get('level')}) of "
                      f"{snap} is in {len(ids)} findings in progress: {', '.join(ids)}. The "
                      "loop is not sure which one it belongs to, so it attached it to none. It "
                      "waits in signals/pending.json."),
                choices=[{"choice": f"attach:{i}", "means": f"it belongs to {i}"} for i in ids]
                + [{"choice": "merge", "means": "these findings are one; merge them "
                    "(`ascender case merge`)"}],
                cluster_id=sig["cluster_id"], pool_id=sig["pool_id"], at=at,
                refs=[f"signals/{snap}.json"])
            _add_pending(pending, sig)
            out["unsure"].append(fp)
            out["inbox"].append(str(path))
            continue
        closed = [c for c in q.with_fingerprint(fp, status="closed")
                  if (c.get("closed") or {}).get("as") in store.REPEAT_INTO]
        if closed:
            case = sorted(closed, key=lambda c: c["case_id"])[-1]
            _record_repeat(q, case, [sig], snap, how="same fingerprint", at=at)
            pending.pop(fp, None)
            out["repeats"].append((case["case_id"], fp))
            continue
        if not sigmod.opens_case(sig):
            out["watch_only"].append(fp)
            continue
        if sig.get("source") == "shape" and not growth.is_growth(sig):
            out["notices"].append(fp)
            continue
        pool = str(sig.get("pool_id"))
        if waste.get(pool) == "off" and no_goal.waste_only(sig, ctx):
            out["watch_only"].append(fp)
            continue
        _add_pending(pending, sig)
        out["waiting"].append(fp)
    write_pending(ws, pending)
    no_goal.settle_waste_questions(ws, by="ascender tick", waste=waste)
    asks: dict[str, list[Mapping[str, Any]]] = {}
    for row in pending.values():        # also those of earlier days that still wait
        if _waits_for_waste(row["signal"], ctx, waste):
            asks.setdefault(str(row["signal"]["pool_id"]), []).append(row["signal"])
    for pool, sigs in sorted(asks.items()):
        path = no_goal.ask_waste(ws, pool=pool, cluster_id=str(sigs[0]["cluster_id"]),
                                 day=snap, sigs=sigs, at=at)
        if path is not None:
            out["inbox"].append(str(path))
    return out


def _record_repeat(q: store.LocalWorkQueue, case: dict[str, Any], sigs: Iterable[Mapping],
                   snap: str, *, how: str, at: Optional[str]) -> None:
    sigs = list(sigs)
    fps = sorted(s["fingerprint"] for s in sigs)
    rep = {"snapshot_id": snap, "fingerprints": fps, "how": how}
    if rep not in case["repeats"]:
        case["repeats"].append(rep)
        q.save(case)
    q.add_events(case["case_id"], [_event(
        "repeat", case, source="tick", who="ascender tick", key=[fps, snap, how],
        snapshot_id=snap, at=at,
        detail={"fingerprints": fps, "how": how,
                "closed_as": (case.get("closed") or {}).get("as"),
                "note": "a done finding is not reopened by a repeat"})])


# --------------------------------------------------------------------------- #
# Grouping files
# --------------------------------------------------------------------------- #


def _auto_label(sig: Mapping[str, Any]) -> str:
    k = sig["key"]
    base = {"rule_pack": k.get("rule"), "headroom": k.get("entry"), "goal": f"goal-{k.get('goal')}",
            "slo": f"slo-{k.get('goal')}-{k.get('tier')}-{k.get('kind')}",
            "shape": f"shape-{k.get('dimension')}-{k.get('part')}",
            "tiers": f"tiers-{k.get('kind')}-{k.get('tier')}-{k.get('measure')}",
            "stalls": f"stalls-{k.get('kind')}-{k.get('role')}",
            "room": f"room-{k.get('role')}",
            "peer_group": f"{k.get('finding')}-{k.get('metric')}-{k.get('group')}"}.get(
        sig["source"], sig.get("what"))
    return store.normalize_label(str(base))


def draft(workspace: Path, *, grouped_by: str = "automatic (one group per flag)"
          ) -> dict[str, Any]:
    """A grouping to start from: one group per waiting signal. Nothing is
    judged; the agent edits it (merge groups, name the goal, say why). A
    flag that names no goal gets the reason its links give
    (no_goal.draft_reason). A flag that waits for its pool's waste question
    is left out."""
    pending = read_pending(workspace)
    ctx = main_goal.Context(workspace)
    waste = no_goal.pool_waste(workspace)
    groups = []
    for fp, p in sorted(pending.items(), key=lambda x: (x[1]["signal"]["pool_id"], x[0])):
        sig = p["signal"]
        if _waits_for_waste(sig, ctx, waste):
            continue
        goal = sig["key"].get("goal") if sig["source"] in ("goal", "slo") else None
        groups.append({
            "pool": sig["pool_id"], "title": sig.get("title") or sig.get("what"),
            "cause_label": _auto_label(sig), "goal": goal,
            **({"goal_why": None, "no_goal": None, "hides": []} if goal
               else no_goal.draft_reason(sig, ctx, waste)),
            "signals": [fp],
            "reason": (f"One group per flag, made automatically; nothing was judged. Seen on "
                       f"{', '.join(p['days'])}."),
            "unsure": None})
    return {"schema": GROUPING_SCHEMA, "grouped_by": grouped_by, "groups": groups}


def _waits_for_waste(sig: Mapping[str, Any], ctx: main_goal.Context,
                     waste: Mapping[str, Optional[str]]) -> bool:
    """A flag that links only to waste, in a pool with no waste key: it
    waits for the pool's waste question (no_goal.ask_waste)."""
    pool = str(sig.get("pool_id"))
    return pool in waste and waste[pool] is None and no_goal.waste_only(sig, ctx)


def write_draft(workspace: Path, doc: Mapping[str, Any], path: Optional[Path] = None) -> Path:
    path = Path(path) if path else Path(workspace) / sigmod.SIGNALS_DIR / "grouping-draft.yaml"
    head = ("# A grouping to start from: one group per waiting flag. Edit it as the\n"
            "# grouping playbook says (references/grouping.md), then run\n"
            "# `ascender group apply --file <this file>`.\n")
    return files.atomic_write_text(path, head + yaml.safe_dump(dict(doc), sort_keys=False,
                                                               allow_unicode=True))


def validate(workspace: Path, doc: Any) -> list[str]:
    """Problems with a grouping file. Empty: fine."""
    errs: list[str] = []
    if not isinstance(doc, Mapping) or doc.get("schema") != GROUPING_SCHEMA:
        return [f"a grouping file is a mapping with schema: {GROUPING_SCHEMA}"]
    if not str(doc.get("grouped_by") or "").strip():
        errs.append("grouped_by: say who grouped (the agent's name)")
    pending = read_pending(workspace)
    goals = store.goal_priorities(workspace)
    ctx = main_goal.Context(workspace)
    waste = no_goal.pool_waste(workspace)
    seen: dict[str, int] = {}
    for i, g in enumerate(doc.get("groups") or []):
        w = f"groups[{i}]"
        if not isinstance(g, Mapping):
            errs.append(f"{w} must be a mapping")
            continue
        fps = list(g.get("signals") or [])
        if not fps:
            errs.append(f"{w}.signals: at least one flag fingerprint")
        pools = set()
        for fp in fps:
            if fp in seen:
                errs.append(f"{w}: {fp} is also in groups[{seen[fp]}]; a flag joins one group")
            seen[fp] = i
            if fp not in pending:
                errs.append(f"{w}: {fp} is not waiting for grouping (signals/pending.json)")
            else:
                pools.add(pending[fp]["signal"]["pool_id"])
        if len(pools) > 1:
            errs.append(f"{w}: its flags come from pools {sorted(pools)}; a group is one pool")
        if pools and g.get("pool") not in pools:
            errs.append(f"{w}.pool {g.get('pool')!r} is not the pool of its flags "
                        f"({', '.join(sorted(pools))})")
        try:
            store.normalize_label(str(g.get("cause_label") or ""))
            if store.normalize_label(str(g.get("cause_label"))) != g.get("cause_label"):
                errs.append(f"{w}.cause_label: write it as "
                            f"{store.normalize_label(str(g.get('cause_label')))!r}")
        except store.CaseError as exc:
            errs.append(f"{w}: {exc}")
        if not str(g.get("title") or "").strip():
            errs.append(f"{w}.title: a short title")
        if not str(g.get("reason") or "").strip():
            errs.append(f"{w}.reason: say why these flags are one cause")
        sigs = [pending[fp]["signal"] for fp in fps if fp in pending]
        for s in sigs:
            if _waits_for_waste(s, ctx, waste):
                errs.append(f"{w}: {s['fingerprint']} is about waste, and pool "
                            f"{s.get('pool_id')} has no waste key: it waits for the pool's "
                            "waste question "
                            f"({no_goal.waste_wait_words(workspace, str(s.get('pool_id')))})")
        goal = g.get("goal")
        if goal is None:
            if no_goal.needs_reason(sigs, str(g.get("pool")), ctx, waste):
                errs += no_goal.problems(g, w, goals.get(str(g.get("pool"))) or {})
        elif goal not in (goals.get(str(g.get("pool"))) or {}):
            errs.append(f"{w}.goal {goal!r} is not a goal of pool {g.get('pool')!r} in "
                        "objective.yaml")
    return errs


def load_file(path: Path) -> Any:
    text = Path(path).read_text(encoding="utf-8")
    return json.loads(text) if Path(path).suffix == ".json" else yaml.safe_load(text)


def _grouping_md(case: Mapping[str, Any], g: Mapping[str, Any], sigs: list[Mapping[str, Any]],
                 grouped_by: str, how: str, at: str) -> str:
    lines = [f"## {g['title']}", "",
             f"Finding `{case['case_id']}`, pool `{case['pool_id']}`, cluster "
             f"`{case['cluster_id']}`. Grouped by {grouped_by} on {at[:10]}: {how}.", "",
             "### Why these flags are one cause", "", str(g["reason"]).strip(), "",
             "### Goal", ""]
    if g.get("goal"):
        lines.append(f"`{g['goal']}` (objective.yaml, pool {case['pool_id']}), named by the "
                     "agent and kept on these flags.")
    else:
        lines.append(f"None named: {g.get('goal_why')}")
    main = case.get("goal") or {}
    if main.get("goal_id"):
        lines.append(f"The finding's main goal: `{main['goal_id']}` "
                     f"({main_goal.words(main)}).")
    elif no_goal.ending_words(main):
        lines.append(f"Ending: {no_goal.ending_words(main)}")
    lines += ["", "### Flags", ""]
    for s in sigs:
        ev = "; ".join(f"`{e['file']}` at `{e['at']}`" for e in (s.get("evidence") or [])[:3])
        more = len(s.get("evidence") or []) - 3
        lines.append(f"- `{s['fingerprint']}` {s.get('key_text')}: level {s.get('level')} on "
                     f"{s['snapshot_id']}" + (f". {s['summary']}" if s.get("summary") else "")
                     + f" Evidence: {ev}" + (f" and {more} more" if more > 0 else "") + ".")
    return "\n".join(lines) + "\n"


def apply(workspace: Path, doc: Mapping[str, Any], *, at: Optional[str] = None,
          queue: Optional[Any] = None) -> dict[str, Any]:
    """Apply a checked grouping. Raises GroupingError listing every problem.
    `queue`: the work queue seam (default: the local one)."""
    from ascender.seams import work_queue
    ws = Path(workspace)
    errs = validate(ws, doc)
    if errs:
        raise GroupingError("the grouping is not right yet:\n  - " + "\n  - ".join(errs))
    at = at or ledger.now_text()
    q = queue or work_queue.local(ws)
    pending = read_pending(ws)
    ctx = main_goal.Context(ws)
    who = str(doc["grouped_by"]).strip()
    out: dict[str, Any] = {"opened": [], "attached": [], "repeats": [], "unsure": [],
                           "merge_offers": [], "no_effect": []}
    from detectors.core import scope
    cluster = scope.load_cluster(ws / "cluster.yaml")
    day_files: dict[str, Optional[dict[str, Any]]] = {}
    for g in doc.get("groups") or []:
        fps = list(g["signals"])
        rows = [pending[fp] for fp in fps]
        sigs = [r["signal"] for r in rows]
        pool = str(g["pool"])
        snap = max(s["snapshot_id"] for s in sigs)
        label = str(g["cause_label"])
        if g.get("unsure"):
            path, _ = inbox.write_item(
                ws, day=snap, kind="grouping-unsure", key=[sorted(fps), label],
                title=f"Grouping question: {g['title']}",
                body=(f"The agent ({who}) was not sure how to group these flags of pool "
                      f"`{pool}`:\n\n" + "\n".join(f"- `{s['fingerprint']}` {s.get('key_text')}"
                                                   for s in sigs)
                      + f"\n\nIts question: {g['unsure']}\n\nThey wait in "
                      "signals/pending.json until you answer here (`ascender inbox "
                      "answer`, the page, or the answer file), or until a later grouping "
                      "places them."),
                choices=UNSURE_CHOICES, cluster_id=cluster.cluster_id, pool_id=pool, at=at)
            out["unsure"].append(str(path))
            continue
        target = None
        how = None
        hits = {c["case_id"]: c for fp in fps for c in q.with_fingerprint(fp, status="open")
                if c["pool_id"] == pool}
        if len(hits) == 1:
            target, how = (next(iter(hits.values())),
                           "shares a fingerprint with this finding in progress")
        elif not hits:
            same = q.with_label(label, pool_id=pool, status="open")
            if len(same) == 1:
                target, how = same[0], f"same cause label `{label}` as this finding in progress"
        if target is None and not hits:
            closed = [c for c in q.with_label(label, pool_id=pool, status="closed")
                      if (c.get("closed") or {}).get("as") in store.REPEAT_INTO]
            if closed:
                case = sorted(closed, key=lambda c: c["case_id"])[-1]
                _record_repeat(q, case, sigs, snap, how=f"same cause label `{label}`", at=at)
                for fp in fps:
                    pending.pop(fp, None)
                out["repeats"].append(case["case_id"])
                continue
        if target is not None:
            for r in rows:
                for d in r["days"]:
                    store.add_signal(target, _pending_sighting(ws, r, d, day_files))
            _link_agent_goal(target, fps, g, who=who, at=at, ctx=ctx)
            if who not in target["grouping"]["by"]:
                target["grouping"]["by"].append(who)
            goal_ev = main_goal.refresh(target, ctx, what=f"group apply ({who})",
                                        source="grouping", at=at)
            q.save(target)
            q.add_events(target["case_id"], ([goal_ev] if goal_ev else []) + [_event(
                "attached", target, source="grouping", who=who, key=[sorted(fps), "grouping"],
                snapshot_id=snap, at=at, detail={"fingerprints": sorted(fps), "how": how,
                                                 "cause_label": label})])
            q.append_grouping(target["case_id"], _grouping_md(target, g, sigs, who, how, at))
            for fp in fps:
                pending.pop(fp, None)
            out["attached"].append(target["case_id"])
            continue
        if len(hits) > 1:
            raise GroupingError(f"group {g['title']!r}: its flags are in several findings "
                                "in progress "
                                f"({sorted(hits)}); merge them first")
        case = store.new_case(
            case_id=q.new_id(pool, snap, label), cluster_id=cluster.cluster_id, pool_id=pool,
            namespace=cluster.pool(pool).namespace if pool in cluster.pool_ids() else None,
            title=str(g["title"]), cause_label=label,
            baseline=store.snapshot_baseline(ws, snap),
            goal={"goal_id": None, "priority": None, "step": None,
                  "why": None if g.get("goal") else g.get("goal_why"),
                  **({} if g.get("goal") or not g.get("no_goal") else
                     {"no_goal": g["no_goal"], "hides": [str(h) for h in g.get("hides") or []]})},
            opened_by=who, opened_from="signals", at=at)
        for r in rows:
            for d in r["days"]:
                store.add_signal(case, _pending_sighting(ws, r, d, day_files))
        _link_agent_goal(case, fps, g, who=who, at=at, ctx=ctx)
        main_goal.refresh(case, ctx, what=f"group apply ({who})", event=False)
        case["grouping"]["by"].append(who)
        other = [c for c in q.with_label(label, pool_id=None, status="open")
                 if c["pool_id"] != pool]
        q.save(case)
        q.add_events(case["case_id"], [_event(
            "opened", case, source="grouping", who=who, key=[sorted(fps), "opened"],
            snapshot_id=snap, at=at,
            detail={"fingerprints": sorted(fps), "cause_label": label,
                    "goal": case["goal"]["goal_id"], "baseline": snap})])
        q.append_grouping(case["case_id"], _grouping_md(case, g, sigs, who, "a new finding",
                                                        at))
        for o in other:
            path, _ = inbox.write_item(
                ws, day=snap, kind="merge-offer", key=sorted([case["case_id"], o["case_id"]]),
                title=f"Same cause in another pool: merge it with {o['case_id']}?",
                body=(f"Finding `{case['case_id']}` (pool `{pool}`) and finding `{o['case_id']}` "
                      f"(pool `{o['pool_id']}`) have the same cause label `{label}`. Findings "
                      "of different pools are never put together by themselves: their numbers "
                      "are separate. Merge them only if one cause really drives both."),
                choices=[{"choice": "merge", "means": f"one cause; merge {case['case_id']} into "
                          f"{o['case_id']} (`ascender case merge {o['case_id']} "
                          f"{case['case_id']}`)"},
                         {"choice": "keep-apart", "means": "two causes; keep both findings"}],
                cluster_id=cluster.cluster_id, pool_id=pool, case_id=case["case_id"], at=at,
                refs=[f"cases/{case['case_id']}/case.json", f"cases/{o['case_id']}/case.json"])
            out["merge_offers"].append(str(path))
        asked = no_goal.ask_no_effect(ws, case, day=snap, at=at,
                                      goals=ctx.goals.get(pool) or {})
        if asked is not None:
            out["no_effect"].append(str(asked))
        for fp in fps:
            pending.pop(fp, None)
        out["opened"].append(case["case_id"])
    write_pending(ws, pending)
    out["closed"] = close_settled_questions(ws, by=f"ascender group ({who})")
    return out


def _link_agent_goal(case: dict[str, Any], fps: Iterable[str], g: Mapping[str, Any], *,
                     who: str, at: str, ctx: main_goal.Context) -> None:
    """The goal the agent named for a group, kept as the agent's link on
    each of the group's flags (ascender.cases.main_goal): goals live on
    flags, and the main goal is worked out from them. A flag whose key or
    rule links that goal already needs no link of the agent's."""
    if not g.get("goal"):
        return
    link = main_goal.agent_link(str(g["goal"]), who=who, at=at,
                                why=" ".join(str(g.get("reason") or "named when grouping")
                                             .split())[:200])
    want = set(fps)
    for s in case["signals"]:
        if s["fingerprint"] not in want:
            continue
        pool = str(s.get("pool_id") or case["pool_id"])
        own = main_goal.worked_out_links(s, ctx.goals.get(pool) or {}, ctx.serves,
                                         waste_on=pool in ctx.waste_on)
        if link["goal_id"] not in {x["goal_id"] for x in own}:
            main_goal.add_agent_link(s, link)


#: A flag line in a grouping question's words, as `apply` writes it.
_FLAG_LINE = re.compile(r"^- `(sig-[0-9a-f]{16})`", re.M)
#: The choices of a grouping question (issue #501). A card written before
#: `watch-only` was added is offered it too (`unsure_choices`).
UNSURE_CHOICES = (
    {"choice": "one-case", "means": "they are one cause; group them"},
    {"choice": "separate", "means": "each is its own finding"},
    {"choice": "watch-only", "means": "neither: open no finding; the flags stop waiting "
     "in signals/pending.json"},
    {"choice": "say", "means": "something else; write it in note"})


def unsure_choices(item: Mapping[str, Any]) -> list[str]:
    """The choices an answer to a grouping question may make: the card's
    own, and any of UNSURE_CHOICES it was written without."""
    own = [str(c) for c in item.get("choices") or []]
    return own + [c["choice"] for c in UNSURE_CHOICES if c["choice"] not in own]


def unsure_flags(item: Mapping[str, Any]) -> list[str]:
    """The flag fingerprints a grouping question names, from its words."""
    flags = inbox.item_text(item).split("\nIts question:", 1)[0]
    return sorted(set(_FLAG_LINE.findall(flags)))


def distinct_labels(groups: list[dict[str, Any]]) -> None:
    """Give each group a cause label no group before it has, in place: two
    flags with the same label would join one finding. The second `foo` is
    `foo-2`, the third `foo-3`; a label that is taken too, such as a flag's
    own `foo-2`, gets the next number that is free (issue #517)."""
    taken: set[str] = set()
    for g in groups:
        base = label = str(g["cause_label"])
        n = 1
        while label in taken:
            n += 1
            label = store.normalize_label(f"{base[:60]}-{n}")
        taken.add(label)
        g["cause_label"] = label


def answer_unsure(workspace: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *,
                  at: Optional[str] = None) -> str:
    """Act on the owner's answer to a grouping question (issue #501).

    one-case    the flags still waiting become one group (`apply`)
    separate    each flag still waiting is its own group (`apply`)
    watch-only  the flags still waiting are dropped from signals/pending.json;
                no finding opens. A later sighting waits again
    say         recorded; the flags keep waiting for the next grouping

    Only the flags that still wait are acted on. Returns what happened;
    raises GroupingError when nothing may be done."""
    ws = Path(workspace)
    iid = str(item["item_id"])
    choice = str(ans.get("choice") or "").strip()
    allowed = unsure_choices(item)
    if choice not in allowed:
        raise GroupingError(f"choice {choice!r} is not one of {allowed}")
    note = str(ans.get("note") or "").strip()
    who = str(ans.get("who") or "").strip()
    if choice == "say":
        if not note:
            raise GroupingError("choice 'say': write `note:` with what")
        return "recorded; the flags wait for the next grouping"
    fps = unsure_flags(item)
    if not fps:
        raise GroupingError(f"item {iid} names no flags")
    pending = read_pending(ws)
    waiting = [fp for fp in fps if fp in pending]
    gone = [fp for fp in fps if fp not in pending]
    left = (f"; {', '.join(gone)} no longer waited" if gone else "")
    if not waiting:
        return "nothing to do: none of its flags waits for grouping now"
    if choice == "watch-only":
        for fp in waiting:
            pending.pop(fp)
        write_pending(ws, pending)
        return (f"watching only: {', '.join(waiting)} no longer wait for grouping; no finding "
                "opened" + left)
    said = (f"{who} said they are {'one problem' if choice == 'one-case' else 'different problems'}"
            f", answering grouping question {iid}" + (f": {note}" if note else "."))
    groups = [g for g in draft(ws)["groups"] if g["signals"][0] in waiting]
    if not groups:
        return ("nothing to do: its flags wait for their pool's waste question "
                f"({no_goal.WASTE_KIND})" + left)
    waiting = [g["signals"][0] for g in groups]
    if choice == "one-case":
        heading = next((l[2:].strip() for l in inbox.item_text(item).splitlines()
                        if l.startswith("# ")), "")
        title = heading.split("Grouping question:", 1)[-1].strip() or groups[0]["title"]
        goals = {g["goal"] for g in groups}
        goal = goals.pop() if len(goals) == 1 else None
        ctx = main_goal.Context(ws)
        sigs = [pending[fp]["signal"] for fp in waiting]
        why = ({"goal_why": None, "no_goal": None, "hides": []} if goal or
               not no_goal.needs_reason(sigs, str(groups[0]["pool"]), ctx,
                                        no_goal.pool_waste(ws))
               else no_goal.joined_reason(groups, who))
        groups = [dict(groups[0], title=title, goal=goal, **why,
                       signals=list(waiting), reason=said)]
    else:
        distinct_labels(groups)
        for g in groups:
            g["reason"] = said
    res = apply(ws, {"schema": GROUPING_SCHEMA, "grouped_by": who, "groups": groups}, at=at)
    done = [f"opened {c}" for c in res["opened"]] + [f"added to {c}" for c in res["attached"]]
    done += [f"a repeat of {c}" for c in res["repeats"]]
    return "grouped: " + "; ".join(done) + left


def close_settled_questions(workspace: Path, *, by: str) -> list[str]:
    """Mark handled each open grouping question that a later grouping
    settled: every flag it names is in a finding of its pool, and none waits
    in signals/pending.json. An item the owner wrote an answer file for is
    left for `inbox apply`. Safe to run twice.

    Also each open merge card one of whose findings is done
    (merge_offers.end_settled), whichever way it was closed."""
    from ascender.cases import ended_cards, merge_offers
    ws = Path(workspace)
    ids = merge_offers.end_settled(ws, by=by)
    hd = inbox.handled(ws) if ids else {}
    ended = [f"{iid}: {hd[iid]['result']}" for iid in ids]
    asked = [it for it in inbox.walk(ws)
             if it["state"] == "open" and it.get("kind") == "grouping-unsure"]
    if not asked:
        return ended
    pending = read_pending(ws)
    placed: dict[tuple[str, str], list[str]] = {}
    for c in store.LocalWorkQueue(ws).all():
        for fp in store.fingerprints(c):
            placed.setdefault((str(c["pool_id"]), fp), []).append(c["case_id"])
    out = []
    for it in asked:
        if str(it["item_id"]) == ended_cards.being_answered():
            continue                # its caller marks it handled with the answer's result
        fps = unsure_flags(it)
        where = [placed.get((str(it.get("pool_id")), fp)) for fp in fps]
        if not fps or any(fp in pending for fp in fps) or not all(where):
            continue
        ids = sorted({cid for w in where for cid in w})
        result = f"not needed: its flags are in {', '.join(ids)}"
        inbox.mark_handled(ws, str(it["item_id"]), by=by, result=result, answer_digest=None)
        out.append(f"{it['item_id']}: {result}")
    return ended + out
