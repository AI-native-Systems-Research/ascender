"""`ascender snapshot`: the snapshot-first daily run (plan Phase 2).

In order:

1. **Record.** `ascender record daily` for every day due: the same
   Prometheus requests as before, no more (its own preview count is used).
   The recorder touches no detector state.
2. **Cluster config.** For the newest finished day only, and only when it
   is less than LATE_AFTER past that day's moment: the kubectl collector
   (ascender.collect). kubectl only shows the present, so an older day's
   config, logs and versions are "not collected: captured late". Without a
   `kubernetes:` block in cluster.yaml nothing is collected: the first
   kubectl read needs the owner's go (A7).
3. **Verdicts.** For each recorded day after the newest verdict, oldest
   first: every detector from the saved replies into the real state. That
   run is the verdict of record. A day not complete yet holds back every
   later day, so the state's history stays in order.
4. **The record.** snapshot.json and not_collected.json for each day touched.

Running it twice for the same day does nothing new: a recorded day is not
asked again, a collected day is not collected again, a day with a verdict
is not run again, and an unchanged snapshot.json is left as it is.
"""
from __future__ import annotations

import argparse
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import yaml

from ascender import progress
from ascender.collect import collect as coll, kube, redact
from ascender.snapshot import manifest, not_collected as nc, seeds, verdict as vd, wrap
from detectors.core import scope, timing

LATE_AFTER = timedelta(hours=24)
NO_BLOCK = ("no `kubernetes:` block in cluster.yaml, so kubectl was not run "
            "(the first kubectl read needs the owner's go, A7)")
TURNED_OFF = "kubectl turned off for this run (--no-kube)"

#: The clock the step timings read (tests swap it). Only the time between two reads is used.
_clock = time.monotonic


def _add_time(timings: dict[str, float], part: str, began: float) -> None:
    timings[part] = round(timings.get(part, 0.0) + _clock() - began, 3)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def moment_of(day: str) -> datetime:
    return timing.parse_moment(timing.moment_for_day(day))


def is_late(day: str, now: datetime) -> bool:
    return now > moment_of(day) + LATE_AFTER


def newest_finished_day(now: datetime) -> str:
    return (now.date() - timedelta(days=1)).isoformat()


def cluster_doc(ws: Path) -> dict[str, Any]:
    return yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8")) or {}


# --------------------------------------------------------------------------- #
# What a run would do
# --------------------------------------------------------------------------- #


def kube_plan(ws: Path, cluster: scope.Cluster, day: str, now: datetime, *,
              no_kube: bool = False) -> tuple[Optional[kube.KubeSettings], Optional[str]]:
    """(settings, None) to collect for `day`; (None, why not) otherwise;
    (None, None) when it is already collected."""
    folder = ws / "snapshots" / day
    done = coll.read_outcome(folder)
    if done is not None and done.get("complete"):
        return None, None
    if no_kube:
        return None, TURNED_OFF
    if is_late(day, now):
        return None, nc.CAPTURED_LATE
    try:
        return kube.settings_from(cluster_doc(ws), cluster.namespaces()), None
    except kube.KubeSetupError as exc:
        return None, NO_BLOCK if "no `kubernetes" in str(exc) else str(exc)


def recorded_days(ws: Path) -> list[str]:
    return [p.name for p in wrap.day_folders(ws / "snapshots")]


def verdict_plan(ws: Path, will_be_complete: Callable[[str], bool], now: datetime,
                 due: Iterable[str] = (), *, watched: Optional[Iterable[str]] = None
                 ) -> tuple[list[str], Optional[str]]:
    """(days to run, oldest first; why the next one waits, or None). The
    first verdict day is seed.json's; with none yet, the oldest recorded (or
    due) day: a pool with no state starts from an empty seed then.
    `watched`: the pools `will_be_complete` waits for (None: every pool);
    only those are named when a pool left out of a day's list holds it."""
    seed = vd.seed_info(ws) or {}
    lines = vd.ledger(ws)
    after = lines[-1]["day"] if lines else None
    days = []
    rstart = _recording_start(ws)
    start = seed.get("first_day") or (lines[0]["day"] if lines else None)
    if start is None:
        # A new chain starts no earlier than the recording start: a day
        # folder before it is never recorded again (issue #416).
        known = sorted(d for d in set(recorded_days(ws)) | set(due)
                       if rstart is None or d >= rstart)
        if not known:
            return [], "no day is recorded yet"
        start = known[0]
    first = date.fromisoformat(start)
    last = date.fromisoformat(newest_finished_day(now))
    d = first
    while d <= last:
        s = d.isoformat()
        d += timedelta(days=1)
        if after is not None and s <= after:
            continue
        if not will_be_complete(s):
            from ascender.recorder import lists as rlists
            left = rlists.pools_left_out(ws / "snapshots" / s)
            mine = None if watched is None else set(watched)
            why = "".join(f"; pool {p} is left out of its list: {w}" for p, w in left.items()
                          if mine is None or p in mine)
            if rstart is not None and s < rstart:
                why += (f". {s} is before the recording start {rstart} in recording.yaml, "
                        f"so it will never be recorded: run `ascender recording set-start "
                        f"{rstart}` to see how the verdict chain starts again")
            else:
                not_built = rlists.list_not_built(ws / "snapshots" / s)
                if not_built is not None:
                    why += "; " + reused_text(s, not_built)
            return days, f"{s} is not complete yet; later verdicts wait for it{why}"
        days.append(s)
    return days, None


def _recording_start(ws: Path) -> Optional[str]:
    """recording.yaml's start, or None when there is none to read."""
    from ascender.recorder import daily as rdaily
    if not (Path(ws) / "recording.yaml").is_file():
        return None
    try:
        return rdaily.recording_start(Path(ws)).isoformat()
    except Exception:  # noqa: BLE001 - the files step says why; the plan goes on
        return None


def reused_text(day: str, why: str) -> str:
    """What to say about a day recorded with another day's list (#417)."""
    return (f"its own question list could not be built ({why}), so it was recorded with "
            "another day's list. The next run builds it again; once the cause is fixed, "
            f"`ascender snapshot --redo {day}` records the day afresh instead")


def reused_waits(ws: Path) -> list[dict[str, str]]:
    """[{"day", "why"}] for each stored day after the newest verdict that was
    recorded with another day's list, oldest first: the verdicts wait on the
    first of them. A day before the recording start is left out: it is never
    recorded again, so neither the next run nor --redo helps it. Reads files
    only."""
    from ascender.recorder import lists as rlists
    rstart = _recording_start(ws)
    lines = vd.ledger(ws)
    after = lines[-1]["day"] if lines else ""
    snaps = ws / "snapshots"
    out = []
    for folder in (wrap.day_folders(snaps) if snaps.is_dir() else []):
        if folder.name <= after or (rstart is not None and folder.name < rstart):
            continue
        try:
            why = rlists.list_not_built(folder)
        except (OSError, ValueError):
            continue
        if why is not None:
            out.append({"day": folder.name, "why": why})
    return out


def reused_wait_line(ws: Path) -> Optional[str]:
    """One plain line naming the oldest reused day the verdicts wait on, its
    current error, and the way out; None when there is none."""
    waits = reused_waits(ws)
    if not waits:
        return None
    w = waits[0]
    more = f" ({len(waits) - 1} later day(s) too)" if len(waits) > 1 else ""
    return (f"{w['day']} holds back every later verdict{more}: "
            f"{reused_text(w['day'], w['why'])}.")


# --------------------------------------------------------------------------- #
# The run
# --------------------------------------------------------------------------- #


def build_record(ws: Path, cluster: scope.Cluster, day: str, now: datetime,
                 kube_why: Optional[str]) -> Path:
    folder = ws / "snapshots" / day
    old = manifest.read(folder)
    if old is not None and old.get("kind") == "wrapped":
        wrap.wrap_day(folder, cluster)
        return folder / manifest.FILE
    out = coll.read_outcome(folder)
    why = kube_why or (nc.CAPTURED_LATE if is_late(day, now) else NO_BLOCK)
    reasons = {"cluster-config": why, "logs": why, "versions": why,
               "state-after": "the verdict run has not run on this snapshot yet",
               "replies": "not recorded yet", "series": "not exported yet"}
    kwargs: dict[str, Any] = {}
    if out is not None:
        kwargs = dict(extra_not_collected=out.get("not_collected") or [],
                      forbidden=out.get("forbidden") or None,
                      inferred=out.get("inferred") or [],
                      cluster_config_at=out.get("captured_at"),
                      late=False)
    else:
        kwargs = dict(late=is_late(day, now))
    doc = manifest.build(folder, cluster, kind="daily", reasons=reasons,
                         verdict=vd.verdict_for(ws, day), **kwargs)
    return manifest.write(folder, doc)


def run(ws: Path, *, confirm: bool, no_kube: bool = False, pause_s: float = 0.5,
        now: Optional[datetime] = None,
        record_fn: Optional[Callable[[Path], int]] = None,
        kube_runner: kube.Runner = kube.subprocess_runner,
        environ: Optional[dict[str, str]] = None,
        run_detect: Optional[Callable[..., Any]] = None,
        timings: Optional[dict[str, float]] = None,
        out: Callable[[str], None] = print) -> int:
    """`timings`: when given, a confirmed run adds the seconds each part took
    (issue #424): "recording", "export", "cluster config", "verdict runs"
    and "the record". A part that had nothing to do is left out, except the
    record, which always runs."""
    from ascender.recorder import daily as rdaily, pace, record
    ws = Path(ws).expanduser().resolve()
    now = now or _now()
    cluster = scope.load_cluster(ws / "cluster.yaml")
    why = pace.parallel_refusal(ws)
    if why:
        out(f"STOPPED: {why}")
        return 2
    due = [d.isoformat() for d in rdaily.days_due(ws, today=now.date())]
    newest = newest_finished_day(now)
    settings, kube_why = kube_plan(ws, cluster, newest, now, no_kube=no_kube)
    reviewed: frozenset[str] = frozenset()
    if settings is not None:
        try:
            reviewed = redact.load_reviewed(ws)
        except redact.ReviewedListError as exc:
            settings, kube_why = None, f"collect.yaml was refused, so kubectl was not run: {exc}"

    if not confirm:
        out("Snapshot plan. Nothing is sent or changed by this preview.")
        if due:
            due_days = [date.fromisoformat(d) for d in due]
            plan = rdaily.preview_plan(ws, due_days) if len(cluster.pools) > 1 else None
            n = plan["total"] if plan else rdaily.preview_requests(ws, due_days)
            out(f"1. Record {', '.join(due)}: {n} GET requests, "
                f"{pace.words(pause_s, pace.workspace_parallel(ws))}, to "
                f"{record._prom_host(ws)} (the same count as `ascender record daily`).")
            for line in rdaily.plan_lines(plan) if plan else []:
                out(line)
        else:
            out("1. Record: nothing due; every day up to yesterday is recorded.")
        if settings is not None:
            plan = coll.plan_calls(cluster)
            out(f"2. Cluster config for {newest}: {plan['get']} `kubectl get` calls and at "
                f"most {plan['logs_at_most']} `kubectl logs` calls (of them, at most "
                f"{plan['log_starts_at_most']} read the start of a vLLM log, once per new "
                f"image, for its version), context "
                f"{settings.context}, namespace(s) {', '.join(settings.namespaces)}. Types: "
                f"{', '.join(kube.RESOURCE_TYPES)}.")
        elif kube_why is None:
            out(f"2. Cluster config for {newest}: already collected.")
        else:
            out(f"2. Cluster config for {newest}: none ({kube_why}).")
        watched = _watched(ws, cluster)
        days, wait = verdict_plan(ws, lambda s: s in due or _complete(ws, s, watched), now,
                                  due=due, watched=watched)
        out(f"3. Verdict runs, no network: {', '.join(days) or 'none'}."
            + (f" Waiting: {wait}." if wait else ""))
        out("Re-run with --confirm to do it.")
        return 2

    # Progress lines on stderr while the run is on (#424). Inside the tick,
    # the tick's run already prints them.
    with progress.running():
        bad = 0
        parts: dict[str, float] = {} if timings is None else timings
        if due:
            began, exported = _clock(), parts.get("export", 0.0)
            rc = (record_fn or (lambda w: rdaily.run_daily(w, pause_s=pause_s, out=out,
                                                           timings=parts)))(ws)
            # The recorder adds its export time itself; the rest of the call is
            # the recording (the questions, the lists and the retention probe).
            took = _clock() - began - (parts.get("export", 0.0) - exported)
            parts["recording"] = round(parts.get("recording", 0.0) + max(0.0, took), 3)
            bad += 1 if rc else 0
        else:
            out("Record: nothing due.")

        if settings is not None:
            # kubectl does not need the day's Prometheus recording: the cluster's
            # present is read now or lost, so it runs even when recording failed.
            (ws / "snapshots" / newest).mkdir(parents=True, exist_ok=True)
            progress.set_day(None)
            progress.step(f"cluster config for {newest}")
            began = _clock()
            out(f"Cluster config for {newest}: collecting with kubectl (get and logs only).")
            res = coll.collect(ws / "snapshots" / newest, cluster, settings,
                               active_epps=_active_epps(ws, cluster, newest),
                               reviewed=reviewed, workspace=ws,
                               runner=kube_runner, environ=environ, say=out)
            out(f"  {len(res.calls)} kubectl calls; {len(res.not_collected)} parts not "
                "collected.")
            if res.login_expired:
                out("  The kubectl login looks expired. Log in again; today's config is lost "
                    "once the day is more than a day old (A8).")
                bad += 1
            elif res.setup_error:
                out(f"  Not run: {res.setup_error}")
                bad += 1
            for c in res.changes:
                out(f"  To confirm ({c['pool_id']}): {c['message']}")
            _add_time(parts, "cluster config", began)
        elif kube_why:
            out(f"Cluster config for {newest}: not collected ({kube_why}).")

        watched = _watched(ws, cluster)
        days, wait = verdict_plan(ws, lambda s: _complete(ws, s, watched), now, due=due,
                                  watched=watched)
        touched = set(due)
        if (ws / "snapshots" / newest).is_dir():
            touched.add(newest)
        began = _clock()
        progress.set_day(None)
        for d in days:
            progress.step(f"verdict run for {d}")
            try:
                line = vd.run_verdict(ws, d, run_detect=run_detect, say=out)
            except vd.VerdictError as exc:
                out(f"Verdict {d}: STOPPED: {exc}")
                bad += 1
                break
            problems = vd.bad_outcomes(line)
            out(f"Verdict {d}: " + ("every detector gave its output from the snapshot."
                                    if not problems else "; ".join(problems)))
            for words in vd.asked_nothing_lines(line):
                out(f"  {words}.")
            bad += 1 if problems else 0
            touched.add(d)
        if days:
            _add_time(parts, "verdict runs", began)
        if wait:
            out(f"Verdicts waiting: {wait}.")
            bad += 1

        progress.step("the record")
        began = _clock()
        _ask_versions_once(ws, newest, out)
        for d in sorted(touched):
            if (ws / "snapshots" / d).is_dir():
                build_record(ws, cluster, d, now, kube_why if d == newest else None)
                hits = (manifest.read(ws / "snapshots" / d) or {}).get("token_scan", {}).get("hits")
                if hits:
                    out(f"TOKEN FOUND in snapshot {d}: {[h['file'] for h in hits]}. Do not share "
                        "it; remove the token and tell the owner.")
                    bad += 1
        _add_time(parts, "the record", began)
        return 1 if bad else 0


def _complete(ws: Path, day: str, watched: Optional[list[str]]) -> bool:
    from ascender.recorder import daily as rdaily
    if watched is None:
        return rdaily.day_complete(ws, date.fromisoformat(day))
    return rdaily.day_complete(ws, date.fromisoformat(day), watched)


def _watched(ws: Path, cluster: scope.Cluster) -> Optional[list[str]]:
    """The watched pools the verdicts wait for; None (every pool, as before)
    when none is onboarding."""
    from ascender import pool_state
    states = pool_state.pool_states(ws, cluster)
    if all(s.watched for s in states.values()):
        return None
    return pool_state.watched(states)


ASKED_VERSIONS = "asked-versions.json"
VERSIONS_QUESTION = ("Which code versions do the pool's EPP and vLLM servers run (image tag "
                     "or commit)? kubectl could not show them. Put the answer in the "
                     "workspace's supplied-versions.yaml as a list of {component, value, "
                     "date, note}; it is kept as a dated fact you supplied.")


def _ask_versions_once(ws: Path, day: str, out: Callable[[str], None]) -> None:
    """When kubectl ran in full for a day but found no versions, and the
    owner supplied none, ask once
    (plan Phase 2). The question is asked again only after the marker file
    is deleted."""
    folder = ws / "snapshots" / day
    done = coll.read_outcome(folder)
    if done is None or not done.get("complete"):
        return           # kubectl did not run (or not fully): nothing to conclude yet
    if (folder / "versions.json").is_file() or (ws / "supplied-versions.yaml").is_file():
        return
    marker = vd.state_root(ws) / vd.CLUSTER / ASKED_VERSIONS
    if marker.is_file():
        return
    out(f"Question for the owner (asked once): {VERSIONS_QUESTION}")
    from detectors.core import files as _files
    _files.atomic_write_json(marker, {"asked_at": timing.format_rfc3339(timing.utc_now()),
                                      "day": day, "question": VERSIONS_QUESTION})


def _active_epps(ws: Path, cluster: scope.Cluster, day: str) -> dict[str, list[str]]:
    """pool -> the EPPs the day's saved traffic names (falls back to cluster.yaml's)."""
    try:
        vars_ = manifest.pool_variables(cluster, ws / "snapshots" / day,
                                        timing.moment_for_day(day))
    except Exception:  # noqa: BLE001 - the EPP sample then follows cluster.yaml
        return {}
    return {p: list(v.get("epps") or []) for p, v in vars_.items() if isinstance(v, dict)}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _ws(args: argparse.Namespace) -> Optional[Path]:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return None
    return Path(os.path.expanduser(args.workspace))


def _cmd_run(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    return run(ws, confirm=args.confirm, no_kube=args.no_kube, pause_s=args.pause)


def _cmd_wrap(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        wrap.wrap_all(ws)
    except wrap.WrapError as exc:
        print(f"STOPPED: {exc}")
        return 1
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    import tempfile
    folder = ws / "snapshots" / args.day
    from ascender.recorder import leftout
    problems = manifest.verify(folder)
    for p in problems:
        print(f"fingerprint: {p}")
    # What `ascender record left-out` added later, with the owner's go: said,
    # and each file it added checked against its record too.
    notes, later = leftout.check(folder)
    for n in notes:
        print(n)
    for p in later:
        print(f"fingerprint: {p}")
    problems = problems + later
    with tempfile.TemporaryDirectory(prefix="ascender-check-") as tmp:
        try:
            diffs = vd.reproduce(ws, args.day, Path(tmp) / "scratch")
        except vd.VerdictError as exc:
            print(f"STOPPED: {exc}")
            return 1
    for d in diffs:
        print(f"verdict: {d}")
    if not problems and not diffs:
        print(f"{args.day}: every file matches its fingerprint, and the detectors rerun from "
              "the snapshot give the verdict of record.")
        return 0
    return 1


def _cmd_labels(args: argparse.Namespace) -> int:
    import json as _json
    from ascender.snapshot import labels
    ws = _ws(args)
    if ws is None:
        return 2
    snap = ws / "snapshots" / args.day
    names = labels.label_names(snap, args.prefix)
    out = {"day": args.day, "metrics": len(names), "objective_like": labels.objective_like(names),
           "labels": names}
    if args.share:
        out["share"] = labels.share_by(snap, args.share[0], args.share[1], epp=args.epp)
    print(_json.dumps(out, indent=1, sort_keys=True))
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("snapshot", help="the snapshot-first daily run (Phase 2)")
    p.add_argument("--workspace", default=None,
                   help="workspace folder (default: $ASCENDER_WORKSPACE, else the current "
                        "folder when it holds a cluster.yaml)")
    p.add_argument("--confirm", action="store_true",
                   help="actually do it (without it, only print the plan)")
    p.add_argument("--no-kube", action="store_true", help="do not run kubectl this time")
    p.add_argument("--pause", type=float, default=0.5,
                   help="seconds between Prometheus requests (default %(default)s; shorter "
                        "only when cluster.yaml's prometheus.min_pause_s allows it)")
    p.set_defaults(func=_cmd_run)
    sub = p.add_subparsers(dest="snapshot_command")
    w = sub.add_parser("wrap", help="wrap the Phase 0 day folders as snapshots (offline)")
    w.add_argument("--workspace", default=argparse.SUPPRESS)
    w.set_defaults(func=_cmd_wrap)
    seeds.add_parser(sub)
    c = sub.add_parser("check", help="check a day's fingerprints, and rerun its verdict on a "
                                     "scratch copy (offline)")
    c.add_argument("--workspace", default=argparse.SUPPRESS)
    c.add_argument("--day", required=True)
    c.set_defaults(func=_cmd_check)
    lb = sub.add_parser("labels", help="label names in a snapshot's raw data, per metric "
                                       "(offline; the objective-label check)")
    lb.add_argument("--workspace", default=argparse.SUPPRESS)
    lb.add_argument("--day", required=True)
    lb.add_argument("--prefix", default="llm_d_epp")
    lb.add_argument("--share", nargs=2, metavar=("METRIC", "LABEL"), default=None,
                    help="a counter's increase per value of one label")
    lb.add_argument("--epp", default=None, help="only this EPP's series (with --share)")
    lb.set_defaults(func=_cmd_labels)
