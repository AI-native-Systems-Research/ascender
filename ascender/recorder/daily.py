"""`ascender record daily`: the one fixed command the scheduled run calls.

For every finished data day from the recording start (workspace
`recording.yaml`) to yesterday that is not complete yet, oldest first:
ask the shared traffic questions, build the question list (its EPP
questions follow that day's traffic, as the tools do), record the replies,
export the raw data. Then refresh the retention probe. A pods day's
frozen traffic carry is written right after its traffic questions; on a
day that asked the endpoint-list question and got its answer by then, it
says so (`scope_by_endpoints`),
and the day's list then scopes each pool by its EPPs' endpoint lists and
adds the day's provisional pools (issue 177 step 2).

A day is complete when its replies have no failures and its export has no
missing chunks. A day left incomplete (for example, the login token expired)
is listed in `snapshots/missed.jsonl` and picked up by the next run while
Prometheus still holds it. Decision A6: back-filling a missed scheduled day
counts as that day's approved daily read. Reading any other window needs a go.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from ascender import progress
from ascender.recorder import lists, pace, rawdata, record, traffic_carry
from ascender.recorder.model import CLUSTER, Question
from ascender.recorder.prom import SafetyError, buildinfo_question

DETECTORS = Path(__file__).resolve().parents[2] / "detectors"
#: The owner's script that saves a new Prometheus token (they run it, never a session).
TOKEN_SCRIPT = DETECTORS.parent / "scripts" / "refresh-prom-token.sh"
#: The clock the export time reads (tests swap it). Only the time between two reads is used.
_clock = time.monotonic


def recording_start(workspace: Path) -> date:
    import yaml
    path = workspace / "recording.yaml"
    if not path.is_file():
        raise SystemExit(f"{path} not found; it sets the first day the daily run records")
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return date.fromisoformat(str(cfg["start"]))


def day_complete(workspace: Path, day: date, pools: Optional[list[str]] = None) -> bool:
    """Every question of the day has an ok reply and its export has nothing
    left. With `pools`, only those pools' part of the day (and the
    cluster-wide questions) counts: the verdicts wait for the watched pools
    only, so an onboarding pool's missing data never holds them back."""
    folder = workspace / "snapshots" / day.isoformat()
    if not (folder / "questions.jsonl").is_file() or not (folder / "manifest.json").is_file():
        return False
    if lists.list_was_reused(folder):
        return False        # recorded from another day's list; build the real one
    left = lists.pools_left_out(folder)
    if left and (pools is None or set(left) & set(pools)):
        return False        # a pool left out for a broken facts file; ask it once fixed
    try:
        qs = record.day_questions(day.isoformat(), workspace)
    except FileNotFoundError:
        return False
    if pools is not None:
        mine = set(pools)
        qs = [q for q in qs if q.pool in mine or q.pool in (None, "", CLUSTER)]
    if record.pending(qs, folder / "replies" / "replies.jsonl"):
        return False
    if pools is None:
        return rawdata.preview_export(workspace, day) == 0
    rows = [r for r in rawdata.export_preview(workspace, day) if set(r["pools"]) & set(pools)]
    return all(r["left"] == 0 for r in rows)


def days_due(workspace: Path, today: Optional[date] = None) -> list[date]:
    today = today or datetime.now(timezone.utc).date()
    start, last = recording_start(workspace), today - timedelta(days=1)
    out = []
    d = start
    while d <= last:
        if not day_complete(workspace, d):
            out.append(d)
        d += timedelta(days=1)
    return out


def _note_missed(workspace: Path, day: date, why: str) -> None:
    path = workspace / "snapshots" / "missed.jsonl"
    line = {"day": day.isoformat(), "noted_at": record._fmt(datetime.now(timezone.utc)), "why": why}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, sort_keys=True) + "\n")


def run_daily(workspace: Path, *, detectors: Path = DETECTORS, pause_s: float = 0.5,
              out=print, only: Optional[list[date]] = None,
              timings: Optional[dict[str, float]] = None) -> int:
    """`only`: record just these of the due days (`ascender snapshot --redo`).
    `timings`: when given, the seconds spent exporting raw data are added
    under "export" (the tick's split of the snapshot step, issue #424)."""
    due = days_due(workspace)
    if only is not None:
        due = [d for d in due if d in set(only)]
    if not due:
        out("Nothing due: every day up to yesterday is complete.")
        return 0
    out(f"Days due: {', '.join(d.isoformat() for d in due)}")
    bad = 0
    for n, d in enumerate(due, 1):  # oldest first
        progress.set_day(n, len(due))
        progress.step(f"recording {d}")
        try:
            # The list follows the EPPs the day's traffic names (C2/C4), so
            # the shared traffic questions are asked first.
            record.ask_traffic_first(d.isoformat(), workspace, pause_s=pause_s, out=out)
            _write_carry(workspace, d, out)
            try:
                lists.write_snapshot(d, workspace, detectors)
            except (SafetyError, rawdata.StopExport):
                raise
            except Exception as exc:  # noqa: BLE001 - a list that cannot be built must not stop the recording
                why = f"{type(exc).__name__}: {exc}"
                out(f"The question list for {d} could not be built: {why}")
                used = lists.write_fallback_snapshot(d, workspace, why)
                if used is None:
                    _note_missed(workspace, d, f"question list not built: {why}")
                    out(f"  no other day's list to reuse; {d} is not recorded. Fix it and the "
                        "next run catches up.")
                    bad += 1
                    continue
                out(f"  recording {d} with {used}'s list, re-timed. The day stays due: once "
                    "the list builds again, the next run asks only what is still missing.")
            left = lists.pools_left_out(workspace / "snapshots" / d.isoformat())
            for pid, why in left.items():
                out(f"  pool {pid} is left out of {d}'s list: {why}.")
            m = record.record_day(d.isoformat(), workspace, pause_s=pause_s, out=out)
            # The recorder's own notes (a reused list, a pool left out) are
            # in the manifest too; they are reasons of their own, not items.
            failed = [x for x in m.not_collected if x["what"] not in ("retention probe",)
                      and not lists.is_recorder_note(str(x["what"]))]
            progress.step(f"raw data for {d}")
            began = _clock()
            try:
                rc = rawdata.export_days(workspace, [d], pause_s=pause_s, out=out)
            finally:
                if timings is not None:
                    timings["export"] = round(timings.get("export", 0.0) + _clock() - began, 3)
            if rc or failed or not day_complete(workspace, d):
                _note_missed(workspace, d, _missed_why(workspace, d, rc, failed, left))
                bad += 1
                if _auth_failed(workspace, d):
                    out("The login token looks expired (HTTP 401/403). Stopping. To renew "
                        "it, from your own terminal: log in with `oc login` to this cluster, "
                        f"then run `{shlex.quote(str(TOKEN_SCRIPT))} --workspace "
                        f"{shlex.quote(str(workspace))}`. It saves the token in the file "
                        "prometheus.token_file names, readable only by you, and never prints "
                        "it. (Your `oc` login token works. A read-only service-account token, "
                        "for example with cluster-monitoring-view, is safer: put that one in "
                        "the file by hand instead if you have it.) Then run the daily "
                        "recording again. The next run catches up.")
                    break
        except (SafetyError, rawdata.StopExport) as exc:
            _note_missed(workspace, d, str(exc))
            out(f"STOPPED on {d}: {exc}")
            return 1
    progress.step("retention probe")
    try:
        # With the server-label check, so this run's probe.json keeps it (and
        # does not wipe out the one `ascender record probe` saved today).
        record.probe_retention(workspace, pause_s=pause_s, server_labels=True)
    except SafetyError as exc:
        out(f"probe skipped: {exc}")
    except ValueError as exc:
        # The fast path's read gate refuses here while its yes is stale; the
        # days above are recorded, so the run is not lost for it.
        out(f"probe skipped: {exc}")
    return 1 if bad else 0


def _write_carry(workspace: Path, day: date, out) -> None:
    """A pods-form day's frozen traffic carry (traffic_carry), written once,
    right after its traffic questions and before its list and manifest. On
    a day that asks the endpoint-list question and has its answer saved by
    then, the carry says the day's pools are scoped by the endpoint lists
    (issue 177 step 2). When that answer failed, the carry does not say so:
    the day's list is built by label, and a later retry that succeeds
    (record_day asks every failed question again) changes nothing, so the
    list and every later copy of the check agree. The
    first pods day's carry waits when the last legacy day has no verdict
    yet (it is seeded from that verdict). A carry that is not written is
    said; the runner writes it later."""
    d = day.isoformat()
    try:
        scoped = record.asks_endpoints(d, workspace) and record.endpoints_read(d, workspace)
        path = traffic_carry.write_carry(workspace, d, wait_for_verdict=True,
                                         scope_by_endpoints=scoped)
        waits = None
        if path is None and not (workspace / "snapshots" / d / traffic_carry.CARRY_FILE).exists() \
                and traffic_carry.day_form(workspace, d) == "pods":
            waits = traffic_carry.seed_waits(workspace, d)
    except Exception as exc:  # noqa: BLE001 - the recording goes on without it
        out(f"  the traffic carry for {day} could not be written ({type(exc).__name__}: "
            f"{exc}); the verdict run writes it")
        return
    if path is not None:
        out(f"  wrote {day}'s traffic carry ({path.name})")
    elif waits:
        out(f"  {day}'s traffic carry waits: {waits}")


def _missed_why(workspace: Path, day: date, rc: int, failed: list, left: dict) -> str:
    """Every reason the day is not complete after its run, joined."""
    why = []
    if rc:
        why.append("export stopped")
    if failed:
        why.append(f"{len(failed)} items not collected")
    if lists.list_was_reused(workspace / "snapshots" / day.isoformat()):
        why.append("its own question list was not built (another day's was reused)")
    if left:
        why.append(f"pool(s) {', '.join(left)} left out of the list (a broken facts file "
                   "or a failed dry run)")
    return "; ".join(why) or "not complete yet (raw data left to export)"


def _auth_failed(workspace: Path, day: date) -> bool:
    folder = workspace / "snapshots" / day.isoformat()
    for p in (folder / "replies" / "replies.jsonl", folder / "export.jsonl"):
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines()[-20:]:
                d = json.loads(line)
                if d.get("http_status") in (401, 403):
                    return True
    return False


def preview_requests(ws: Path, due: list[date]) -> int:
    """How many GET requests a run for these due days sends, the retention
    probe included. Sends nothing. Prints why a list cannot be built."""
    return preview_plan(ws, due)["total"]


def preview_plan(ws: Path, due: list[date], *, say=print) -> dict[str, Any]:
    """What a run for these due days sends, per pool. Sends nothing.

    {"total": n, "days": {day: {"pools": {pool: {"questions", "export",
    "export_how"}}, "_cluster": n, "unlisted": {pool: why}}}, "probe": n}.
    "_cluster" holds the questions that cover every namespace (buildinfo,
    the shared traffic questions). Export rows are per namespace, under the
    namespace's first pool."""
    total = 0
    days: dict[str, Any] = {}
    for d in due:
        day = d.isoformat()
        built: Optional[list[Question]] = None
        unlisted: dict[str, str] = {}
        snap = ws / "snapshots" / day
        # A day recorded with another day's list stays due so the run builds
        # its own list again: the preview tries that build too (#417).
        reused = (snap / "questions.jsonl").is_file() and lists.list_was_reused(snap)
        if reused or not (snap / "questions.jsonl").is_file():
            try:
                b = lists._build(d, DETECTORS, ws)
                built, unlisted = b.questions, dict(b.unlisted)
            except Exception as exc:  # noqa: BLE001 - the preview says so and goes on
                if reused:
                    say(f"The question list for {d} still cannot be built: "
                        f"{type(exc).__name__}: {exc}. The day was recorded with another "
                        "day's list; the run would reuse one again, and the day stays due.")
                else:
                    say(f"The question list for {d} cannot be built: {type(exc).__name__}: "
                        f"{exc}. The run would reuse another day's list.")
        replies = snap / "replies" / "replies.jsonl"
        if reused and built is not None:
            # As the run asks once write_snapshot has put the built list in.
            todo = record.pending([buildinfo_question()] + list(built)
                                  + record.extra_questions(day, ws), replies)
            say(f"The question list for {d} builds now: {len(todo)} questions still to ask. "
                "The run replaces the reused list with it.")
        else:
            todo = None
        try:
            if todo is None:
                todo = record.pending(record.day_questions(day, ws), replies)
        except FileNotFoundError:
            # buildinfo, then the list, then the recorder's extras for the day
            # (the shared traffic questions, and each namespace's EPP build info).
            todo = [buildinfo_question()] + list(built or []) + record.extra_questions(day, ws)
        pools: dict[str, dict[str, Any]] = {}
        cluster_n = 0
        for q in todo:
            if q.pool in (None, "", CLUSTER):
                cluster_n += 1
            else:
                pools.setdefault(q.pool, {"questions": 0, "export": 0})["questions"] += 1
        n_x, _b, rows = rawdata.requests_left(ws, d)
        for r in rows:
            e = pools.setdefault(r["pools"][0], {"questions": 0, "export": 0})
            e["export"] += r["requests"]
            e["export_how"] = ("left to fetch" if r["left"] is not None
                               else (r.get("estimate") or {}).get("how"))
        days[day] = {"pools": pools, CLUSTER: cluster_n, "unlisted": unlisted}
        total += len(todo) + n_x
    # The same list run_daily asks: the points and the server-label checks.
    probe = len(record.probe_questions(datetime.now(timezone.utc).date(), workspace=ws))
    return {"total": total + probe, "days": days, "probe": probe}


def plan_lines(plan: dict[str, Any]) -> list[str]:
    """The per-pool part of a preview, in plain words."""
    out = []
    for day, info in plan["days"].items():
        out.append(f"   {day}: {info[CLUSTER]} cluster-wide (every namespace at once)")
        for pid, e in info["pools"].items():
            how = f" ({e['export_how']})" if e.get("export_how") and e["export"] else ""
            out.append(f"   {day}: pool {pid}: {e['questions']} questions, {e['export']} raw "
                       f"data requests{how}")
        for pid, why in info["unlisted"].items():
            out.append(f"   {day}: pool {pid}: no detector questions: {why}")
    out.append(f"   retention probe: {plan['probe']}")
    return out


def _cmd_daily(args: argparse.Namespace) -> int:
    ws = Path(os.path.expanduser(args.workspace))
    if not args.confirm:
        due = days_due(ws)
        print(f"Days due: {', '.join(d.isoformat() for d in due) or 'none'}.")
        if not due:
            print("Nothing to send.")
            return 2
        plan = preview_plan(ws, due)
        if len(record.load_cluster(ws).get("pools") or []) > 1:
            print("\n".join(plan_lines(plan)))
        return record._refuse(plan["total"], ws, args.pause, pace.workspace_parallel(ws))
    return run_daily(ws, pause_s=args.pause)


def register(sub: "argparse._SubParsersAction") -> None:
    p = sub.add_parser("daily", help="the scheduled run: record and export every day due")
    record._common(p)
    p.set_defaults(func=_cmd_daily)
