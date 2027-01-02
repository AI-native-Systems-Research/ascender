"""`ascender tick`: one turn of the loop (plan Phase 3).

The tick is the only clock: the loop has no timer. Whoever runs the agent
schedules a session that runs this command (skills/ascender-tick).

In order:

1. **Snapshot.** `ascender snapshot --confirm`: record every day due, read
   the cluster's config for the newest day, give each new day its verdict.
   Skipped with `--snapshot D` (an existing snapshot; nothing is read from
   the cluster).
2. For each day not ticked yet, oldest first:
   - **Busy periods** (verdict/busy.json): offline, each pool's busy windows
     from the 30 s data (ascender/busy.py). With `rules: on` in windows.yaml
     it says which pools' busy rules are due: `ascender busy rules` starts
     the local Prometheus, which the tick itself never does.
   - **Goal check** (verdict/goals.json): offline, from the snapshot, also
     on the busy windows.
   - **Waste check** (verdict/waste.json): offline, the headroom tool's
     waste figures for each pool whose waste is on (ascender/waste.py).
   - **Shape check** (verdict/shape.json): offline, the pool's traffic shape
     against the 7 days before (ascender/shape.py).
   - **Tier check** (verdict/tiers.json): offline, each priority tier at busy
     moments, against the holdback (ascender/tiers.py).
   - **Router check** (verdict/routers.json): offline, which router served
     each pool per 30 s step, and each takeover judged (ascender/routers.py).
   - **Stall check** (verdict/stalls.json): offline, each vLLM server that
     hung while it held requests, from the 30 s steps (ascender/stalls.py).
   - **Signals** (signals/<day>.json), through the signals-in seam.
   - **Triage**: each signal is attached to its open case, recorded as a
     repeat on a closed "nothing to do" case, or left waiting for grouping.
   - **Change check** (changes/<day>.json, Phase 5): the day against the
     last one that holds each part. A change that touches a closed case
     reopens it, with an inbox item saying why; an open case it touches
     pauses at its next stage (staleness). Pools and metric names that
     changed, a new llm-d or vLLM image, and an edit to objective.yaml get
     inbox items. It opens no case and launches nothing.
   - **Traffic stop**: a pool whose EPP rules stopped gets an inbox item.
   - **Card expiry** (ascender/changes/expiry.py): an earlier day's card
     whose question the day shows is gone closes itself and says why: a
     traffic-stop item once the pool's router checks run again; a
     which-pool item (unmapped-epp, possible-new-pool) once the day's
     traffic check places its InferencePools with one pool, or watches it
     as a provisional pool; a server-in-no-pool, server-in-two-pools or
     pool-no-servers item once the day's servers check no longer shows it.
     Only open items (no answer) of an earlier day; never cluster.yaml.
   - **Due dates**: dates whose day has come get an inbox item.
   - **Follow-ups** (Phase 6, ascender.cases.followup): a shipped change
     whose check is due is compared with its predicted gain and its side
     effects, from the stored goal checks. Held: the case closes. Not held:
     a new linked case opens and this one closes. Can't tell: an inbox item
     asks the owner. It starts no program (checkouts wait for
     `ascender case tidy`).
   - **Prediction checks** (#209, phase 8, ascender.sim.prediction): a
     shipped change that a simulator run predicted is looked for in the
     change watch's day files. Once it is live and 3 days with it are
     saved, those days are compared with the 3 before, on the goals the
     simulator predicted (sim/predictions.jsonl). Before the follow-ups,
     so the follow-up's due-day check finds the record. It reads saved
     data only.
   - **The daily view** (views/<day>.md).

   A day with no verdict of record is not ticked: the tick says so for
   that day, reads nothing for it, and goes on with the other days.

   Before the days, findings opened before short IDs get their number
   (F-33, in the order they opened) and the measured part of their title,
   once (ascender/cases/numbers.py, measured.py).
3. **Grouping.** With `--group auto`, one case per waiting signal. Without
   it, the signals wait, and the agent groups them by the playbook
   (references/grouping.md) with `ascender group draft` / `apply`.
4. **Rung 3** (Phase 7). Each case waiting at rung 3 (for the owner's go,
   or for results from the owner's test cluster) is listed with its item.
   The tick never acts on one, and nothing times out: it waits for the
   owner.

How long it took: the tick says how long the snapshot step, each day and
the whole tick took, and each day's line in signals/ticks.jsonl keeps
`timings` (seconds per part, and the snapshot step of the run). The
snapshot step is split into its parts too (`run.snapshot_parts`:
recording, export, cluster config, verdict runs, the record); a line
written before the split has only `run.snapshot_step`.

Running it twice for the same day opens nothing new. The tick never
approves, launches, files, captures or reconciles anything; a test checks
its code cannot reach them. It reads `ASCENDER_UNATTENDED` only to say so.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import yaml

from ascender import busy as busymod
from ascender import shape as shapemod
from ascender import stalls as stallsmod
from ascender import tiers as tiersmod
from ascender import routers as routersmod
from ascender import waste as wastemod
from ascender import goals as goalmod, inbox, ledger, notices, signals as sigmod, unattended, view
from ascender import progress
from ascender.cases import followup, group, measured, numbers
from ascender.rules import costkey
from ascender.sim import prediction as predmod
from ascender.changes import expiry, objective_watch, run as changes_run
from ascender.seams import signals_in, work_queue
from detectors.core import files, scope

TICKS = "ticks.jsonl"

#: The clock the timings read (tests swap it). Only the time between two reads is used.
_clock = time.monotonic


def took_text(seconds: float) -> str:
    """A time in plain words: "under 1 s", "41 s", "3 min", "1 h 05 min"."""
    s = int(round(seconds))
    if s < 1:
        return "under 1 s"
    if s < 60:
        return f"{s} s"
    m = int(round(seconds / 60))
    if m < 60:
        return f"{m} min"
    return f"{m // 60} h {m % 60:02d} min"


class _Timer:
    """How long each part of one day took, part after part (seconds)."""

    def __init__(self) -> None:
        self.start = self.last = _clock()
        self.parts: dict[str, float] = {}

    def lap(self, part: str) -> None:
        now = _clock()
        self.parts[part] = round(self.parts.get(part, 0.0) + now - self.last, 3)
        self.last = now

    def doc(self) -> dict[str, Any]:
        return {"total": round(self.last - self.start, 3), "parts": dict(self.parts)}


def timing_line(doc: Mapping[str, Any]) -> str:
    """'took 41 min: goal check 1 min, ...', the slowest part first
    ('took 3 s' when no part was timed)."""
    parts = sorted(doc["parts"].items(), key=lambda kv: -kv[1])
    return f"took {took_text(doc['total'])}" + (
        ": " + ", ".join(f"{k} {took_text(v)}" for k, v in parts) if parts else "")


def _n(count: int, one: str) -> str:
    return f"{count} {one if count == 1 else one + 's'}"


def ticks_path(ws: Path) -> Path:
    return Path(ws) / sigmod.SIGNALS_DIR / TICKS


def ticked(ws: Path) -> dict[str, dict[str, Any]]:
    p = ticks_path(ws)
    if not p.is_file():
        return {}
    out = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            out[d["snapshot_id"]] = d
    return out


def _record_tick(ws: Path, line: dict[str, Any]) -> None:
    rows = ticked(ws)
    rows[line["snapshot_id"]] = line
    files.atomic_write_text(ticks_path(ws), "".join(json.dumps(rows[k], sort_keys=True) + "\n"
                                                    for k in sorted(rows)))


def has_verdict(ws: Path, snap_id: str) -> bool:
    """The day has a verdict of record. Only such a day can be ticked."""
    return (Path(ws) / "snapshots" / snap_id / "verdict" / "summary.json").is_file()


def _traffic_items(ws: Path, cluster: scope.Cluster, snap_id: str, at: Optional[str]
                   ) -> list[str]:
    summary_p = ws / "snapshots" / snap_id / "verdict" / "summary.json"
    if not summary_p.is_file():
        return []
    summary = json.loads(summary_p.read_text(encoding="utf-8"))
    out = []
    for pid, p in (summary.get("pools") or {}).items():
        if not p.get("epp_rules_stopped") or p.get("onboarding"):
            continue        # an onboarding pool runs no EPP rule: nothing was stopped
        tr = (((summary.get("cluster_checks") or {}).get("traffic") or {}).get("pools")
              or {}).get(pid) or {}
        reasons = tr.get("reasons") or []
        path, _ = inbox.write_item(
            ws, day=snap_id, kind="traffic-stop", key=[pid],
            title=f"Pool {pid}: the traffic check stopped its EPP rules on {snap_id}",
            body=(f"On {snap_id} the loop could not tell which EPP carried pool `{pid}`'s "
                  f"traffic (status `{p.get('traffic_status')}`), so every rule that reads the "
                  "EPP was stopped for this pool in all three detectors. Other pools were not "
                  "touched.\n\nWhat the check saw:\n\n"
                  + "\n".join(f"- {r}" for r in reasons or ["(no reason recorded)"])
                  + f"\n\nShares by EPP: {json.dumps(tr.get('shares') or {}, sort_keys=True)}"),
            choices=[{"choice": "confirm-epp", "means": "the EPP named in note is the pool's "
                      "active EPP now: put it in cluster.yaml (role active, since this day)"},
                     {"choice": "wait", "means": "keep the stop; look again on the next tick"},
                     {"choice": "say", "means": "something else; write it in note"}],
            cluster_id=cluster.cluster_id, pool_id=pid, at=at,
            refs=[f"snapshots/{snap_id}/verdict/summary.json"])
        out.append(str(path))
    return out


def _due_items(ws: Path, snap_id: str, at: Optional[str]) -> list[str]:
    q = work_queue.local(ws)
    out = []
    for case in q.open_cases():
        changed = False
        for d in case.get("due") or []:
            if d.get("noted") or str(d.get("on")) > snap_id:
                continue
            if d.get("kind") == "follow-up" and case.get("stage") == "follow-up":
                continue        # the follow-up check below does these itself
            path, _ = inbox.write_item(
                ws, day=snap_id, kind="due", key=[case["case_id"], d.get("kind"), d.get("on")],
                title=f"{d.get('kind')} is due ({d.get('on')})",
                body=(f"This finding has a {d.get('kind')} due on {d.get('on')}. Why: "
                      f"{d.get('why') or 'not given'}."),
                choices=[{"choice": "run", "means": "do it at the next session"},
                         {"choice": "later", "means": "put it off; give a date in note"}],
                cluster_id=case["cluster_id"], pool_id=case["pool_id"],
                case_id=case["case_id"], at=at)
            d["noted"] = True
            changed = True
            q.add_events(case["case_id"], [ledger.make(
                "due-noted", who="ascender tick", source="tick", cluster_id=case["cluster_id"],
                pool_id=case["pool_id"], case_id=case["case_id"],
                key=[d.get("kind"), d.get("on")], snapshot_id=snap_id, at=at,
                detail={"kind": d.get("kind"), "on": d.get("on"), "inbox": str(path)})])
            out.append(str(path))
        if changed:
            q.save(case)
    return out


def _prediction_checks(ws: Path, snap_id: str, res: dict[str, Any], at: Optional[str],
                       out: Callable[[str], None]) -> None:
    """#209, phase 8: each shipped change a simulator run predicted, checked
    against the days it was live (ascender.sim.prediction). Prints a line
    when a check's state changes."""
    for case in work_queue.local(ws).all():
        if not predmod.due(case):
            continue
        old = (case["prediction"].get("check") or {}).get("state")
        try:
            r = predmod.check(ws, case["case_id"], day=snap_id, at=at)
        except (OSError, ValueError, KeyError) as exc:
            res["problems"].append(f"prediction check of {case['case_id']}: "
                                   f"{type(exc).__name__}: {exc}")
            continue
        res.setdefault("prediction_checks", []).append(
            {"case_id": case["case_id"], "state": r.get("state")})
        if r.get("state") != old:
            out(f"  prediction {case['case_id']}: {r.get('state')}: {r.get('why')}")


def _follow_ups(ws: Path, snap_id: str, res: dict[str, Any], at: Optional[str],
                out: Callable[[str], None]) -> list[str]:
    """Phase 6: each shipped change whose follow-up is due. Inbox paths."""
    items = []
    for case in work_queue.local(ws).open_cases():
        if case.get("stage") != "follow-up" or followup.due_entry(case, snap_id) is None:
            continue
        try:
            r = followup.check(ws, case["case_id"], day=snap_id, at=at)
        except (OSError, ValueError, KeyError) as exc:
            res["problems"].append(f"follow-up of {case['case_id']}: "
                                   f"{type(exc).__name__}: {exc}")
            continue
        m = r.get("measured") or {}
        out(f"  follow-up {case['case_id']}: {m.get('outcome')}"
            + (f"; new finding {r['new_case']}" if r.get("new_case") else "")
            + ("; asked the owner" if r["state"] == "asked" else ""))
        res.setdefault("follow_ups", []).append(
            {"case_id": case["case_id"], "outcome": m.get("outcome"),
             "new_case": r.get("new_case")})
        if r.get("item_id"):
            items.append(str(inbox.inbox_dir(ws) / f"{r['item_id']}.md"))
    return items


def _change_check(ws: Path, cluster: scope.Cluster, snap_id: str, res: dict[str, Any],
                  at: Optional[str], out: Callable[[str], None]) -> list[str]:
    """The Phase 5 change check for one day (decision Q8). Inbox paths."""
    days = changes_run.snapshot_days(ws)
    if snap_id not in days:
        out(f"  change check: skipped, snapshots/{snap_id} has no snapshot.json")
        return []
    try:
        doc = changes_run.process_day(ws, snap_id, cluster=cluster, days=days, at=at)
    except (OSError, ValueError, KeyError) as exc:
        res["problems"].append(f"change check: {type(exc).__name__}: {exc}")
        out(f"  change check: STOPPED: {exc}")
        return []
    res["change_signals"] = len(doc["signals"])
    res["reopened"] = len(doc["rechecks"])
    res["paused_stale"] = len(doc.get("stale") or [])
    res["watch_started"] = len((doc.get("watch") or {}).get("started") or [])
    out(f"  change check: {len(doc['signals'])} change flag(s), {len(doc['rechecks'])} "
        f"done finding(s) reopened, {res['watch_started']} done finding(s) watched after a "
        f"change, {res['paused_stale']} finding(s) in progress paused as "
        f"maybe stale; see changes/{snap_id}.json")
    if any(x.get("code") for x in (doc.get("versions") or {}).get("changes") or []):
        out(f"  code-diff review due: ascender changes code-review --day {snap_id}")
    paths = [str(ws / i["path"]) for i in doc["inbox"] if i.get("path")]
    try:
        obj = objective_watch.check(ws, day=snap_id, cluster=cluster, at=at)
    except (OSError, ValueError, KeyError) as exc:
        res["problems"].append(f"objective check: {type(exc).__name__}: {exc}")
        out(f"  objective check: STOPPED: {exc}")
        return paths
    for line in objective_watch.lines(obj):
        out(line)
    if obj.get("item"):
        paths.append(str(ws / obj["item"]["path"]))
    return paths


def _checks_question(ws: Path, cluster: scope.Cluster, snap_id: str, res: dict[str, Any],
                     at: Optional[str], out: Callable[[str], None]) -> list[str]:
    """The one-time checks question (issue #192), once a week of days is
    stored: which of the six new checks open findings."""
    from ascender import checks_review
    try:
        iid = checks_review.ask(ws, snap_id, cluster=cluster, at=at)
    except (checks_review.ChecksError, sigmod.SignalError, shapemod.ShapeError,
            inbox.InboxError, OSError, ValueError) as exc:
        res["problems"].append(f"checks question: {exc}")
        out(f"  checks question: STOPPED: {exc}")
        return []
    if iid is None:
        return []
    out(f"  checks question: a week of days is stored; {iid} asks which checks open findings.")
    return [iid]


def _rule_lint_cards(ws: Path, cluster: scope.Cluster, snap_id: str, sdoc: Mapping[str, Any],
                     res: dict[str, Any], at: Optional[str],
                     out: Callable[[str], None]) -> list[str]:
    """One card per rule the day's run left out because its rule file fails
    the lint (issue #414); an earlier card closes by itself once the rule
    runs again (ascender.rule_lint)."""
    from ascender import rule_lint
    try:
        got = rule_lint.cards(ws, snap_id, cluster=cluster, pools=sdoc.get("pools") or {}, at=at)
    except (inbox.InboxError, OSError, ValueError) as exc:
        res["problems"].append(f"rule lint cards: {exc}")
        out(f"  rule lint cards: STOPPED: {exc}")
        return []
    if got["closed"]:
        res["rule_lint_cards_closed"] = got["closed"]
        out(f"  rule lint: {_n(len(got['closed']), 'card')} closed by itself: the rule "
            "lints clean now.")
    for iid in got["written"]:
        out(f"  rule lint: {iid} says a rule was left out because its file fails the lint.")
    return list(got["written"])


def process_day(ws: Path, snap_id: str, *, cluster: scope.Cluster, group_mode: str = "agent",
                at: Optional[str] = None, out: Callable[[str], None] = print,
                run_timings: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """One snapshot through the loop. Safe to run twice. Its line in
    ticks.jsonl keeps how long each part took (`timings`), and
    `run_timings` (the snapshot step of the tick that went through it)."""
    ws = Path(ws)
    res: dict[str, Any] = {"snapshot_id": snap_id, "read_from": "verdict", "problems": []}
    out(f"{snap_id}:")
    if not has_verdict(ws, snap_id):
        # Nothing is read for such a day: no goal check, no flags, no view,
        # and no line in ticks.jsonl, so a verdict given later can be ticked.
        why = (f"no verdict of record (snapshots/{snap_id}/verdict/summary.json), "
               "so this day is not ticked")
        out(f"  {why}.")
        res["problems"].append(why)
        res["not_ticked"] = True
        return res
    timer = _Timer()
    bdoc = None
    progress.step(f"busy periods for {snap_id}")
    try:
        bdoc, _ran = busymod.run(ws, snap_id, cluster=cluster)
        for line in busymod.lines(bdoc):
            out(f"  busy {line}")
    except (busymod.BusyError, OSError, ValueError) as exc:
        res["problems"].append(f"busy periods: {exc}")
        out(f"  busy periods: STOPPED: {exc}")
    try:
        for line in busymod.rules_due(ws, snap_id, bdoc):
            out(f"  busy {line}")
    except (busymod.BusyError, OSError, ValueError) as exc:
        out(f"  busy rules: not checked ({exc})")
    timer.lap("busy periods")
    progress.step(f"goal and waste checks for {snap_id}")
    try:
        gdoc, ran = goalmod.run(ws, snap_id, cluster=cluster)
        for line in goalmod.lines(gdoc):
            out(f"  goal {line}")
    except goalmod.GoalError as exc:
        res["problems"].append(f"goal check: {exc}")
        out(f"  goal check: STOPPED: {exc}")
    try:
        wdoc, _ran = wastemod.run(ws, snap_id, cluster=cluster)
        for line in wastemod.lines(wdoc):
            out(f"  {line}")
    except (OSError, ValueError, yaml.YAMLError) as exc:
        res["problems"].append(f"waste check: {exc}")
        out(f"  waste check: STOPPED: {exc}")
    timer.lap("goal check")         # the waste check is timed with it
    progress.step(f"shape check for {snap_id}")
    try:
        hdoc, _ran = shapemod.run(ws, snap_id, cluster=cluster)
        for line in shapemod.lines(hdoc):
            out(f"  shape {line}")
    except (shapemod.ShapeError, OSError, ValueError) as exc:
        res["problems"].append(f"shape check: {exc}")
        out(f"  shape check: STOPPED: {exc}")
    timer.lap("shape check")
    progress.step(f"tier check for {snap_id}")
    try:
        tdoc, _ran = tiersmod.run(ws, snap_id, cluster=cluster)
        for line in tiersmod.lines(tdoc):
            out(f"  tiers {line}")
    except (tiersmod.TierError, OSError, ValueError) as exc:
        res["problems"].append(f"tier check: {exc}")
        out(f"  tier check: STOPPED: {exc}")
    timer.lap("tier check")
    progress.step(f"router check for {snap_id}")
    try:
        rdoc, _ran = routersmod.run(ws, snap_id, cluster=cluster)
        for line in routersmod.lines(rdoc):
            out(f"  routers {line}")
    except (routersmod.RouterError, OSError, ValueError) as exc:
        res["problems"].append(f"router check: {exc}")
        out(f"  router check: STOPPED: {exc}")
    timer.lap("router check")
    progress.step(f"stall check for {snap_id}")
    try:
        sdoc_, _ran = stallsmod.run(ws, snap_id, cluster=cluster)
        for line in stallsmod.lines(sdoc_):
            out(f"  stalls {line}")
    except (stallsmod.StallError, OSError, ValueError) as exc:
        res["problems"].append(f"stall check: {exc}")
        out(f"  stall check: STOPPED: {exc}")
    timer.lap("stall check")
    try:
        sdoc = signals_in.local(ws).signals_for(snap_id)
    except sigmod.SignalError as exc:
        # The flags can't be built (say rules/watch-only.yaml can't be read):
        # this day is not ticked, so it is ticked once the file is fixed.
        why = f"flags: STOPPED: {exc}; this day is not ticked"
        out(f"  {why}.")
        res["problems"].append(why)
        res["not_ticked"] = True
        return res
    tri = group.triage(ws, sdoc, at=at)
    timer.lap("flags and triage")
    res["signals"] = len(sdoc["signals"])
    res.update({k: len(v) for k, v in tri.items() if k != "inbox"})
    items = list(tri["inbox"])
    items += _change_check(ws, cluster, snap_id, res, at, out)
    timer.lap("change check")
    items += _traffic_items(ws, cluster, snap_id, at)
    # Card expiry (issue 177 step 3): an earlier day's card whose question
    # this day shows is gone closes itself, with the standing rule on or off.
    ended = expiry.end_cleared(ws, snap_id, cluster, at)
    for part, key in (("traffic_stops", "traffic_stops_ended"),
                      ("placed", "placed_items_ended"), ("cleared", "cleared_items_ended")):
        if ended[part]:
            res[key] = ended[part]
    for line in expiry.lines(ended, _n):
        out(line)
    items += _due_items(ws, snap_id, at)
    _prediction_checks(ws, snap_id, res, at, out)
    items += _follow_ups(ws, snap_id, res, at, out)
    items += _checks_question(ws, cluster, snap_id, res, at, out)
    items += _rule_lint_cards(ws, cluster, snap_id, sdoc, res, at, out)
    timer.lap("follow-ups and inbox items")
    for pid, p in sdoc["pools"].items():
        for nj in p.get("not_judged") or []:
            res["problems"].append(f"{pid}: not judged: {nj}")
    if group_mode == "auto" and group.read_pending(ws):
        applied = group.apply(ws, group.draft(ws), at=at)
        res["opened"] = len(applied["opened"])
        items += applied["merge_offers"] + applied["unsure"] + applied["no_effect"]
        timer.lap("grouping")
    from ascender.cases import main_goal
    try:
        changed = main_goal.refresh_open(ws, at=at)
    except (OSError, ValueError) as exc:
        changed = []
        res["problems"].append(f"main goals: {exc}")
        out(f"  main goals: STOPPED: {exc}")
    for line in changed:
        out(f"  goal changed: {line}")
    if changed:
        res["goals_changed"] = len(changed)
    res["inbox"] = len(items)
    view.write(ws, snap_id, view.build(ws, snap_id, cluster=cluster))
    timer.lap("daily view")
    out(f"  {_n(res['signals'], 'flag')}; {res['attached']} joined findings in progress, "
        f"{res['repeats']} repeated findings already done, {res['waiting']} waiting for "
        f"grouping, {res['watch_only']} only for watching"
        + (f", {_n(res['notices'], 'traffic change')} as notices (no finding alone)"
           if res.get("notices") else "")
        + (f", {_n(res['opened'], 'finding')} started" if "opened" in res else "")
        + f"; {_n(len(items), 'inbox item')} for this day.")
    res["timings"] = timer.doc()
    if run_timings:
        res["timings"]["run"] = dict(run_timings)
    out(f"  This day {timing_line(res['timings'])}.")
    _record_tick(ws, dict(res, ticked_at=at or ledger.now_text()))
    return res


def rung3_lines(ws: Path) -> list[str]:
    """Cases waiting on a rung 3 hand-off (Phase 7). Shown, never acted on:
    the owner's go and the test cluster are theirs, and nothing times out."""
    out = []
    for case in work_queue.local(ws).open_cases():
        if case.get("waiting") != "waiting-rung3":
            continue
        r3 = case.get("rung3") or {}
        since = r3.get("prepared_at") or "an earlier session"
        if (r3.get("approved") or {}).get("who"):
            out.append(f"Finding {case['case_id']} waits for its rung 3 results (since {since}; go "
                       f"by {r3['approved']['who']}): when the owner's test run is done, "
                       f"answer item {r3.get('results_item')}")
        else:
            out.append(f"Finding {case['case_id']} waits for the owner's rung 3 go (since {since}; "
                       f"cost {r3.get('cost_text') or 'in the item'}): item {r3.get('item_id')}")
    if out:
        out.append(f"{_n(len(out), 'finding')} {'waits' if len(out) == 1 else 'wait'} at rung "
                   "3. The tick does nothing about them; "
                   "they wait until the owner answers.")
    return out


def days_to_tick(ws: Path) -> list[str]:
    from ascender.snapshot import verdict as vd
    done = ticked(ws)
    return [l["day"] for l in vd.ledger(ws) if l["day"] not in done]


def _notice(ws: Path, out: Callable[[str], None], shown: tuple[list[str], list[str]] = ([], [])
            ) -> tuple[list[str], list[str]]:
    """What waits on you (ascender.notices), as plain lines, then each
    problem reading it not shown already. A problem never stops the tick.
    Returns (lines, problems)."""
    w = notices.waiting(ws)
    text = notices.lines(w)
    for line in text:
        out(line)
    for p in w["problems"]:
        if p not in shown[1]:
            out(f"  problem: {p}")
    return text, list(w["problems"])


def run(ws: Path, *, snapshots: Optional[list[str]] = None, confirm: bool = False,
        no_kube: bool = False, group_mode: str = "agent", at: Optional[str] = None,
        snapshot_run: Optional[Callable[..., int]] = None,
        out: Callable[[str], None] = print) -> int:
    """One tick. Its first lines say what waits on you as it starts; if the
    tick changed that, its last lines say it again, after "After this
    tick:" (findings guide design, owner 2026-11-25, "Telling you")."""
    ws = Path(ws).expanduser().resolve()
    first = _notice(ws, out)
    # Progress lines on stderr while a run that does the work is on (#424);
    # a preview prints none.
    with (progress.running() if confirm or snapshots else contextlib.nullcontext()):
        rc = _run(ws, snapshots=snapshots, confirm=confirm, no_kube=no_kube,
                  group_mode=group_mode, at=at, snapshot_run=snapshot_run, out=out)
    if notices.lines(notices.waiting(ws)) != first[0]:
        out("After this tick:")
        _notice(ws, out, shown=first)
    return rc


def _run(ws: Path, *, snapshots: Optional[list[str]], confirm: bool, no_kube: bool,
         group_mode: str, at: Optional[str], snapshot_run: Optional[Callable[..., int]],
         out: Callable[[str], None]) -> int:
    try:
        cluster = scope.load_cluster(ws / "cluster.yaml")
    except scope.ClusterConfigError as exc:
        out(f"STOPPED: cluster.yaml cannot be read: {exc}")
        return 1
    started = _clock()
    run_timings: dict[str, Any] = {}
    if unattended.is_set():
        out(f"Unattended ({unattended.ENV} is set): cheap steps only; no human choice is made.")
    bad = 0
    if snapshots:
        days = list(snapshots)
        for d in days:
            if not (ws / "snapshots" / d).is_dir():
                out(f"STOPPED: no snapshot {d}")
                return 2
    else:
        from ascender.recorder import pace
        from ascender.snapshot import daily
        why = pace.parallel_refusal(ws)     # the tick has no --pause, so the CLI check skips it
        if why:
            out(f"STOPPED: {why}")
            return 2
        snap = snapshot_run or daily.run
        if not confirm:
            snap(ws, confirm=False, no_kube=no_kube, out=out)
            out(f"4. Tick, no network: {', '.join(days_to_tick(ws)) or 'no day yet'} (and any "
                "day the snapshot step gives a verdict).")
            out("Re-run with --confirm to do it.")
            return 2
        # The real snapshot run says how long each of its parts took; a
        # snapshot run handed in (tests) is timed as one step, as before.
        snap_parts: dict[str, float] = {}
        rc = snap(ws, confirm=True, no_kube=no_kube, out=out,
                  **({} if snapshot_run else {"timings": snap_parts}))
        run_timings["snapshot_step"] = round(_clock() - started, 3)
        if snap_parts:
            run_timings["snapshot_parts"] = dict(snap_parts)
        step = {"total": run_timings["snapshot_step"], "parts": snap_parts}
        out(f"Snapshot step {timing_line(step)}.")
        bad += 1 if rc else 0
        days = days_to_tick(ws)
    for line in costkey.rename_in_workspace(ws, cluster.cluster_id):
        out(line)
    # Findings opened before short IDs and measured titles (issue #148): each
    # gets its number and its measured part once. Only those fields change.
    for line in numbers.number_old(ws) + measured.fill_old(ws):
        out(line)
    if not days:
        out("Tick: no new day to go through.")
    if days:
        run_timings["days_in_run"] = len(days)
    loop_start = _clock()
    for n, d in enumerate(days, 1):
        progress.set_day(n, len(days))
        res = process_day(ws, d, cluster=cluster, group_mode=group_mode, at=at, out=out,
                          run_timings=run_timings)
        bad += 1 if res["problems"] else 0
        for p in res["problems"]:
            out(f"  problem: {p}")
    end = _clock()
    total, loop_s = end - started, end - loop_start
    snap_s = run_timings.get("snapshot_step")
    # The rest: the one-off fixes to old files before the days (cost key,
    # finding numbers), which no day's parts count.
    rest = total - loop_s - (snap_s or 0.0)
    bits = ([f"snapshot step {took_text(snap_s)}"] if snap_s is not None else []) \
        + [f"{_n(len(days), 'day')} through the loop {took_text(loop_s)}"] \
        + ([f"the rest {took_text(rest)}"] if rest >= 1 else [])
    out(f"Tick took {took_text(total)}: {', '.join(bits)}.")
    waiting = group.read_pending(ws)
    if waiting:
        out(f"{_n(len(waiting), 'flag')} {'waits' if len(waiting) == 1 else 'wait'} for grouping. "
            "Group them as references/grouping.md says: `ascender group draft`, edit the file, "
            "then `ascender group apply --file F`.")
    for line in rung3_lines(ws):
        out(line)
    # Only items still open wait on you: an answered or handled item stays in
    # inbox/ as a record (inbox.status), and must not be called waiting.
    if any(inbox.status(ws, it) == "open" for it in inbox.items(ws)):
        out(f"The items waiting on you are in {inbox.inbox_dir(ws)}.")
    return 1 if bad else 0


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cmd(args: argparse.Namespace) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    return run(Path(os.path.expanduser(args.workspace)), snapshots=args.snapshot,
               confirm=args.confirm, no_kube=args.no_kube, group_mode=args.group)


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("tick", help="one turn of the loop: snapshot, goals, flags, findings, "
                                    "inbox (Phase 3)")
    p.add_argument("--workspace", default=None)
    p.add_argument("--snapshot", action="append", default=None, metavar="DAY",
                   help="tick this existing snapshot only, reading nothing from the cluster "
                        "(repeat for several, oldest first)")
    p.add_argument("--confirm", action="store_true",
                   help="take the snapshot and tick (without it, only print the plan)")
    p.add_argument("--no-kube", action="store_true", help="do not run kubectl this time")
    p.add_argument("--group", choices=("agent", "auto"), default="agent",
                   help="agent (default): new flags wait for the agent's grouping; auto: one "
                        "finding per flag")
    p.set_defaults(func=_cmd)
