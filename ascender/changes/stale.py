"""The staleness check: every open case, on every new snapshot (plan Phase 5).

A case's evidence stays frozen on its baseline snapshot, so its analysis
can be repeated. Each new snapshot day runs a cheap check on every open
case:

1. **Did config or code change in a way that touches it?** The same
   "touches" rule as the re-check of closed cases (recheck.touched): same
   pool, and the settings, versions or components the case depends on.
   "After the evidence" means after the case's baseline day: a change the
   frozen snapshot already holds touches nothing.
2. **Are the original symptoms still there?** For each of the case's
   signals: seen on this day; not seen (the tool's output for the pool was
   read and does not hold it); or not known (no signals file for the day,
   the tool's output is missing, or the pool is still onboarding). Missing
   is never "gone". A goal or SLO flag is not seen only when goals.json
   judged its own goal (and tier) that day and found it met: a goal that
   was not judged, or is not in the file, is not known (`_goal_look`).

Nothing touches it: nothing happens. Something does: the case **pauses at
its next stage**. Its `waiting` becomes `paused-stale`, its `stale` field
records why, a `paused-stale` event is written (source `change`, who
"ascender changes"), and an inbox item (kind `staleness`) offers the
choices its stage allows (`choices_at`). Before the study's answer is final
(open, plan, plan review, run, draft answer):

    close-resolved   the change fixed it: close the case as "resolved"
    re-baseline      freeze the evidence again on the new snapshot; a plan
                     made on the old one is drafted again
    keep-going       the change does not matter here; go on from where it
                     paused

From verdict on, the study's answer is final and a re-baseline would not
run it again (owner, 2026-12-02: "It makes no sense that I have inbox items
for studies that have a final answer"), so the item offers instead:

    keep-going       the answer still holds: go on from where it paused
    close-resolved   the change fixed it: close the case as "resolved"
    new-finding      end this finding and open a new one on the newest
                     snapshot, with its question, a pointer to this one's
                     final answer and approved facts, linked both ways

The owner chooses in chat or through the item; each choice is an event
(ascender.cases.staleness, which this module does not import). Here the
loop only pauses: it makes no choice, starts nothing, and stops nothing
already running. A launch in flight goes on and its results are still
copied into the case; every step that would move the case on (open, plan,
plan review, launch go, draft, verdict) refuses until the owner chooses.

The symptoms are shown, not acted on: a touching change pauses the case
whether or not they are still there.

The frozen evidence is never changed here: no snapshot file and no
baseline is written, only the case's `waiting` and `stale` fields, the
event and the item.

Safe to run twice. The event's ID comes from the case and the day, and it
keeps the check it was written for, so a second run for the same day reads
that back (`paused_on`). A case paused on an earlier day and not answered
yet keeps that item: a later touching change is added to the same pause
(an event; no second item).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from ascender import inbox, ledger, signals as sigmod
from ascender.cases import store
from ascender.changes import recheck

WHO = "ascender changes"
SOURCE = "change"
PAUSED = store.PAUSED_STALE
EVENT = "paused-stale"
KIND = "staleness"
CHOICES = (
    ("close-resolved", "the change fixed it: the finding is done, \"resolved\" (if the "
                       "symptoms come back, a new finding starts)"),
    ("re-baseline", "freeze the evidence again on the new snapshot; a plan made on the old one "
                    "is drafted again"),
    ("keep-going", "the change does not matter for this finding: go on from where it paused"),
    ("new-finding", "end this finding and open a new one on the newest snapshot: it asks the "
                    "same question again, points at this finding's final answer and approved "
                    "facts, and the two are linked"),
)
#: Stages a re-baseline sends back to Plan (the plan was made on the old
#: evidence), and stages it leaves as they are. From verdict on the study's
#: answer is final: a re-baseline is refused there (ascender.cases.staleness).
BACK_TO_PLAN = ("plan-review", "run", "draft-answer")
STAY = ("open", "plan")
#: The choices at each kind of stage, in the order the item lists them.
EARLY_CHOICES = ("close-resolved", "re-baseline", "keep-going")
FINAL_CHOICES = ("keep-going", "close-resolved", "new-finding")
#: What a choice means once the study's answer is final.
_FINAL_MEANS = {"keep-going": "the answer still holds: go on from where it paused"}


def answer_final(stage: Any) -> bool:
    """True from verdict on: the study's answer is final, so a re-baseline
    would not run it again."""
    return stage not in STAY + BACK_TO_PLAN


def choices_at(stage: Any) -> tuple[str, ...]:
    """The choices a finding paused at this stage may take."""
    return FINAL_CHOICES if answer_final(stage) else EARLY_CHOICES


def choice_rows(stage: Any) -> list[dict[str, str]]:
    """The item's choices for this stage: [{choice, means}]."""
    means = dict(CHOICES)
    if answer_final(stage):
        means.update(_FINAL_MEANS)
    return [{"choice": c, "means": means[c]} for c in choices_at(stage)]


#: A signal's source -> the input in signals/<day>.json that holds it.
_INPUT = {"rule_pack": "rule_pack", "peer_group": "peer_group", "headroom": "headroom",
          "goal": "goals", "slo": "goals"}
#: Sources read from goals.json by their own goal (and tier), not by "the
#: file is there": a goal can be in the file without being judged.
_GOAL_SOURCES = ("goal", "slo")


def baseline_day(case: Mapping[str, Any]) -> Optional[str]:
    return str((case.get("baseline") or {}).get("snapshot_id") or "") or None


# --------------------------------------------------------------------------- #
# Symptoms
# --------------------------------------------------------------------------- #


#: The event that changes one rule's fit in rules/fitted.yaml
#: (ascender.rules.change.CHANGED; not imported, to keep this module light).
FIT_CHANGED = "rule-fit-changed"


def _off_word(state: Any) -> bool:
    # YAML 1.1 reads a bare off as false (ascender.rules.change._state_word).
    return state is False or str(state).strip().lower() == "off"


def turned_off(ws: Path) -> dict[tuple[str, str], Optional[str]]:
    """(pool, rule) -> the day it was turned off (None: not known), for
    every rule turned off for a pool in rules/fitted.yaml. The day is the
    newest `rule-fit-changed` event that turned it off. Nothing to read
    (no file, not YAML): {}. Reads only."""
    p = Path(ws) / "rules" / "fitted.yaml"
    if not p.is_file():
        return {}
    try:
        import yaml
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:          # not readable or not YAML: no reason to give
        return {}
    out: dict[tuple[str, str], Optional[str]] = {}
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    for pid, entry in (pools or {}).items() if isinstance(pools, Mapping) else ():
        rules = (entry or {}).get("rules") if isinstance(entry, Mapping) else None
        for rid, fit in (rules or {}).items() if isinstance(rules, Mapping) else ():
            if isinstance(fit, Mapping) and _off_word(fit.get("state")):
                out[(str(pid), str(rid))] = None
    if not out:
        return out
    try:
        evs = ledger.read(ledger.workspace_events(ws))
    except (OSError, ValueError):
        evs = []
    for e in evs:
        if not isinstance(e, Mapping) or not isinstance(e.get("detail"), Mapping):
            continue
        det = e["detail"]
        key = (str(det.get("pool")), str(det.get("rule")))
        if e.get("kind") == FIT_CHANGED and key in out and \
                isinstance(det.get("to"), Mapping) and _off_word(det["to"].get("state")):
            out[key] = str(e.get("at") or "")[:10] or None
    return out


def off_text(off: Mapping[str, Any]) -> str:
    """A flag's reason when its rule is turned off for its pool."""
    since = f" since {off['since']}" if off.get("since") else ""
    return f"its rule {off.get('rule')} is turned off for pool {off.get('pool')}{since}"


def _read_json(ws: Path, rel: Any) -> Optional[Any]:
    try:
        return json.loads((Path(ws) / str(rel)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _because(what: str, why: Any) -> str:
    return f"{what}: {why}" if why else what


def _goal_look(doc: Any, pid: Any, key: Mapping[str, Any], file: str, day: str
               ) -> tuple[Optional[bool], str]:
    """(seen, why) for a `goal` or `slo` flag not in the day's flags, from
    goals.json (`doc`). False only when its goal (kind window: its tier;
    kind budget: its tier's period) was judged that day and is met (within,
    for a budget). Not judged, not in the file, or (oddly) missed with no
    flag raised: None. Never "the file is there, so it is gone"."""
    gid = str(key.get("goal") or "")
    if not isinstance(doc, Mapping):
        return None, f"{file} could not be read"
    pool = (doc.get("pools") or {}).get(pid)
    rows = (pool or {}).get("goals") if isinstance(pool, Mapping) else None
    row = next((g for g in rows or [] if isinstance(g, Mapping) and str(g.get("id")) == gid),
               None)
    if row is None:
        return None, f"goal {gid} for pool {pid} is not in {file}"
    if key.get("source") == "goal":
        res = row.get("result")
        if res == "met":
            return False, f"read {file}; goal {gid} was judged and met on {day}"
        if res == "missed":
            return None, f"{file} has goal {gid} missed on {day}, but its flag is not there"
        return None, _because(f"goal {gid} was not judged on {day}", row.get("why"))
    tier, kind = str(key.get("tier") or ""), str(key.get("kind") or "")
    block = row.get("slo") if isinstance(row.get("slo"), Mapping) else {}
    t = (block.get("tiers") or {}).get(tier)
    if not isinstance(t, Mapping):
        return None, _because(f"goal {gid} has no SLO result for tier {tier} on {day}",
                              block.get("why"))
    if kind == "budget":
        p = t.get("period") if isinstance(t.get("period"), Mapping) else {}
        res = p.get("result")
        if res == "within":
            return False, (f"read {file}; goal {gid} tier {tier} was judged within its "
                           f"error budget on {day}")
        if res == "over":
            return None, (f"{file} has goal {gid} tier {tier} over its error budget on "
                          f"{day}, but its flag is not there")
        return None, _because(f"goal {gid} tier {tier}'s error budget was not judged on {day}",
                              p.get("why"))
    if kind != "window":
        return None, f"a {kind or 'typed'} SLO flag is not read from {file}"
    res = t.get("result")
    if res == "met":
        return False, f"read {file}; goal {gid} tier {tier} was judged and met on {day}"
    if res == "missed":
        return None, (f"{file} has goal {gid} tier {tier} missed on {day}, but its flag is "
                      "not there")
    return None, _because(f"goal {gid} tier {tier} was not judged on {day}", t.get("why"))


def symptoms(ws: Path, case: Mapping[str, Any], day: str) -> dict[str, Any]:
    """{summary, signals: [{fingerprint, title, seen: True|False|None, why,
    rule_off}]}. `rule_off` ({pool, rule, since}, or None): the flag is not
    seen and its rule is turned off for its pool in rules/fitted.yaml, so
    `why` says that, not that the tool's output does not hold it. It is
    still `seen: False`: whether such a flag should count at all is the
    owner's call (issue #36), not decided here."""
    doc = sigmod.read(ws, day)
    off = turned_off(ws) if doc is not None else {}
    fps = {s.get("fingerprint") for s in (doc or {}).get("signals") or []}
    goal_docs: dict[str, Any] = {}
    rows = []
    for s in case.get("signals") or []:
        fp = s.get("fingerprint")
        src = str((s.get("key") or {}).get("source") or s.get("source") or "")
        pid = s.get("pool_id") or case.get("pool_id")
        row = {"fingerprint": fp, "title": s.get("title") or s.get("key_text"),
               "seen": None, "why": None, "rule_off": None}
        if doc is None:
            row["why"] = f"no flags file for {day} (signals/{day}.json)"
        elif fp in fps:
            row["seen"] = True
        else:
            pinfo = (doc.get("pools") or {}).get(pid)
            inp = ((pinfo or {}).get("inputs") or {}).get(_INPUT.get(src, ""))
            if pinfo is None:
                row["why"] = f"pool {pid} is not in signals/{day}.json"
            elif pinfo.get("onboarding"):
                row["why"] = f"pool {pid} is onboarding: {pinfo['onboarding']}"
            elif src not in _INPUT:
                row["why"] = f"a {src or 'typed'} flag is not read from a tool's output"
            elif not inp or inp.get("missing"):
                row["why"] = f"the {src} output for pool {pid} is missing on {day}"
            elif src in _GOAL_SOURCES:
                file = str(inp.get("file") or "")
                if file not in goal_docs:
                    goal_docs[file] = _read_json(ws, file)
                key = dict(s.get("key") or {}, source=src)
                for f in ("goal", "tier", "kind"):
                    key.setdefault(f, s.get(f))
                row["seen"], row["why"] = _goal_look(goal_docs[file], pid, key, file, day)
            else:
                row["seen"] = False
                rid = str((s.get("key") or {}).get("rule") or "")
                if rid and (str(pid), rid) in off:
                    row["rule_off"] = {"pool": str(pid), "rule": rid,
                                       "since": off[(str(pid), rid)]}
                    row["why"] = off_text(row["rule_off"])
                else:
                    row["why"] = f"read {inp.get('file')}; it does not hold this flag"
        rows.append(row)
    seen = [r["seen"] for r in rows]
    if not rows:
        summary = "the finding has no flags to look for (a typed question)"
    elif all(x is True for x in seen):
        summary = "still there"
    elif all(x is False for x in seen):
        summary = "gone"
    elif all(x is None for x in seen):
        summary = "not known"
    elif True in seen:
        summary = "some still there"
    else:
        summary = "some gone, the rest not known"
    return {"summary": summary, "day": day, "signals": rows}


# --------------------------------------------------------------------------- #
# Looking at a pause again (ascender.cases.staleness's recommendation, and the
# map's routine check, issue #148). Reads only.
# --------------------------------------------------------------------------- #


def _signal_days(ws: Path) -> list[str]:
    d = Path(ws) / "signals"
    return sorted(p.stem for p in d.glob("*.json") if p.stem[:1].isdigit()) if d.is_dir() else []


def newest_look(ws: Path, case: Mapping[str, Any], rec: Mapping[str, Any]) -> dict[str, Any]:
    """The finding's flags on the newest day that has a flags file, on or
    after the newest day the pause names (symptoms)."""
    days = list(rec.get("days") or [])
    floor = max(days) if days else ""
    later = [d for d in _signal_days(ws) if d >= floor]
    day = later[-1] if later else (floor or None)
    if not day:
        return {"summary": "not known", "day": None, "signals": []}
    return symptoms(ws, case, day)


def pause_hits(rec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every change the pause's checks name, once each."""
    seen: dict[str, dict[str, Any]] = {}
    for chk in rec.get("checks") or []:
        for h in chk.get("changes") or []:
            seen.setdefault(str(h.get("fingerprint")), dict(h))
    return list(seen.values())


def keep_going_from(choice: str, hits: Sequence[Mapping[str, Any]],
                    look: Mapping[str, Any]) -> Any:
    """The keep-going step's conditions for this pause, whether the standing
    rule is on or not (standing_rule.read_stale_keep_going). A Reading,
    never an approval."""
    from ascender import standing_rule
    rows = list(look.get("signals") or [])
    return standing_rule.read_stale_keep_going(
        recommended=choice, hits=hits, seen=[r.get("seen") for r in rows],
        day=look.get("day"), turned_off=[r.get("rule_off") for r in rows])


def keep_going_reading(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """For the map (issue #148): Ascender's saved recommendation on this
    paused finding (`ascender case stale-recommend`), and the keep-going
    step's conditions as they are now, read from the files (the pause
    record, the newest flags). Reads only; approves nothing.

    {"recommendation": the saved one or None, "reading": a Reading or None,
    "changed": why the saved one no longer fits this pause, or None}. None
    when the finding is not paused by a change. The reading is worked out
    for the saved choice (its first condition is that Ascender recommends
    keep-going), and is None with no saved one. `changed`: it names another
    item than the pause's, or a change touched the finding after Ascender
    looked. One saved before it kept the changes it looked at can't be
    told: not known counts as changed."""
    rec = case.get("stale") or {}
    if case.get("waiting") != PAUSED or not rec or rec.get("choice"):
        return None
    saved = rec.get("recommendation")
    if not isinstance(saved, Mapping) or saved.get("choice") not in [c for c, _m in CHOICES]:
        return {"recommendation": None, "reading": None, "changed": None}
    hits = pause_hits(rec)
    changed = None
    if saved.get("item_id") != rec.get("item_id"):
        changed = (f"it was made for item {saved.get('item_id')}, not this pause's "
                   f"({rec.get('item_id')})")
    elif not isinstance(saved.get("changes"), list):
        changed = ("it does not say which changes it looked at, so whether one came since "
                   "is not known")
    elif sorted(str(h.get("fingerprint")) for h in hits) != sorted(map(str, saved["changes"])):
        changed = "a change touched the finding after Ascender looked"
    return {"recommendation": dict(saved), "changed": changed,
            "reading": keep_going_from(str(saved["choice"]), hits,
                                       newest_look(ws, case, rec))}


# --------------------------------------------------------------------------- #
# Finding and pausing
# --------------------------------------------------------------------------- #


def find(ws: Path, cases: Iterable[Mapping[str, Any]], changes: Iterable[Mapping[str, Any]],
         *, day: str) -> list[dict[str, Any]]:
    """One entry per open case that today's changes touch."""
    changes = list(changes)
    out = []
    for c in cases:
        if c.get("status") != "open":
            continue
        base = baseline_day(c)
        if base is not None and base >= day:
            continue
        hits = recheck.hits_for(c, changes)
        if not hits:
            continue
        out.append({"case_id": c["case_id"], "pool_id": c["pool_id"],
                    "cluster_id": c.get("cluster_id"), "title": c.get("title"),
                    "stage": c.get("stage"), "baseline_day": base,
                    "conditions": dict(c.get("conditions") or {}), "changes": hits,
                    "symptoms": symptoms(ws, c, day),
                    "item_id": inbox.item_id(day, KIND, [c["case_id"]])})
    return out


def _events(q: store.LocalWorkQueue, case_id: str, day: str) -> list[dict[str, Any]]:
    return [e for e in q.events(case_id) if e.get("kind") == EVENT
            and e.get("source") == SOURCE and e.get("snapshot_id") == day]


def _covered(case: Mapping[str, Any], day: str) -> bool:
    """True when the case's pause record (current or past) holds `day`."""
    recs = [case.get("stale") or {}] + list(case.get("stale_history") or [])
    return any(day in (r.get("days") or []) for r in recs)


def paused_on(workspace: Path, day: str) -> dict[str, dict[str, Any]]:
    """case ID -> the check a change on `day` paused it for. A half-done
    pause (the event written, the case not marked) is finished here."""
    q = store.LocalWorkQueue(workspace)
    out: dict[str, dict[str, Any]] = {}
    for c in q.all():
        evs = _events(q, c["case_id"], day)
        if not evs:
            continue
        entry = dict((evs[0].get("detail") or {}).get("check") or {})
        out[c["case_id"]] = entry
        if c["status"] == "open" and not _covered(c, day):
            _mark(q, c, entry, day, at=evs[0].get("at"))
    return out


def _mark(q: store.LocalWorkQueue, case: dict[str, Any], entry: Mapping[str, Any], day: str,
          at: Optional[str]) -> None:
    rec = case.get("stale") or {}
    if rec and rec.get("choice") is None and case.get("waiting") == PAUSED:
        rec["days"] = sorted(set(rec.get("days") or []) | {day})
        rec.setdefault("checks", []).append(dict(entry, day=day))
    else:
        case["stale"] = {"days": [day], "item_id": entry.get("item_id"),
                         "paused_at": at, "stage": case.get("stage"),
                         "was_waiting": case.get("waiting"),
                         "baseline_day": baseline_day(case),
                         "checks": [dict(entry, day=day)], "choice": None}
    case["waiting"] = PAUSED
    q.save(case)


def pause(workspace: Path, entry: Mapping[str, Any], *, day: str, at: Optional[str] = None
          ) -> Optional[dict[str, Any]]:
    """Pause the open case a check found. Returns the check as recorded (its
    `item` says whether a new inbox item is wanted), or None when the case
    is no longer open."""
    q = store.LocalWorkQueue(workspace)
    case = q.get(entry["case_id"])
    if case["status"] != "open":
        return None
    rec = case.get("stale") or {}
    still = rec.get("choice") is None and case.get("waiting") == PAUSED and bool(rec)
    check = dict(entry, still_paused_from=rec.get("days", [None])[0] if still else None)
    if still:
        check["item_id"] = rec.get("item_id")
    # The event first: if the case save is cut short, paused_on finishes it.
    q.add_events(case["case_id"], [ledger.make(
        "paused-stale", who=WHO, source=SOURCE, cluster_id=case["cluster_id"], pool_id=case["pool_id"],
        case_id=case["case_id"], key=["stale", day], snapshot_id=day, at=at,
        detail={"stage": case.get("stage"), "was_waiting": case.get("waiting"),
                "check": check})])
    _mark(q, case, check, day, at=at)
    return check


# --------------------------------------------------------------------------- #
# The inbox item
# --------------------------------------------------------------------------- #


def _seen_word(x: Optional[bool]) -> str:
    return {True: "still seen", False: "not seen", None: "not known"}[x]


def item(check: Mapping[str, Any], day: str, why: Sequence[str] = ()) -> dict[str, Any]:
    """The pause's inbox item. `why`: the "Why this asks you" block
    (standing_rule.why_lines), added once Ascender recommended and the
    standing rule's check said no (ascender.cases.staleness)."""
    cid = check["case_id"]
    sy = check.get("symptoms") or {}
    lines = [f"This finding is in progress, at stage **{check.get('stage')}**. "
             f"Its evidence is frozen on {check.get('baseline_day') or 'an unknown day'}.",
             "", f"On {day} these changes were seen, and they touch it:", ""]
    lines += [f"- {c.get('title')} (`{c['fingerprint']}`): {c['why']}"
              for c in check.get("changes") or []]
    lines += ["", f"Are the original symptoms still there on {day}? **{sy.get('summary')}**.",
              ""]
    lines += [f"- {r.get('title') or r['fingerprint']}: {_seen_word(r.get('seen'))}"
              + (f" ({r['why']})" if r.get("why") and r.get("seen") is not True else "")
              for r in sy.get("signals") or []]
    lines += ["", "So the finding is paused at its next stage (`paused-stale`). Nothing was "
              "stopped and nothing was started; the frozen evidence was not changed."]
    if why:
        lines += [""] + list(why)
    stage = check.get("stage")
    if answer_final(stage):
        lines += ["", f"Its study's answer is final (stage {stage}), so it is not studied "
                  "again here: keep going if the answer still holds, close it if the change "
                  "fixed it, or end it and open a new finding on the newest snapshot."]
    lines += ["", f"In chat: `ascender case stale {cid} --choice "
              f"{'|'.join(choices_at(stage))} --who <your name>`. "
              f"See changes/{day}.json for each change."]
    return {"kind": KIND, "key": [cid], "title": f"Paused: a change on {day} may have "
            "made its evidence stale", "body": "\n".join(lines),
            "choices": choice_rows(stage),
            "cluster_id": check.get("cluster_id") or "", "pool_id": check["pool_id"],
            "case_id": cid, "refs": [f"changes/{day}.json", f"cases/{cid}/case.json"]}


def reason(check: Mapping[str, Any], day: str) -> str:
    titles = "; ".join(str(c.get("title") or c["fingerprint"]) for c in check["changes"])
    return f"a change on {day} may make this finding's evidence stale: {titles}"
