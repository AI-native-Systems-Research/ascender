"""`ascender record so-far`: today's data so far, for a fresh cluster.

    ascender record so-far [--workspace W]
    ascender record so-far [--workspace W] --digest CODE --who NAME --quote "..."

The daily run records only finished UTC days, so on a fresh cluster nothing
can be fitted or learned until the day after setup. The owner (2026-12-09)
wants to start "with whatever is available, even if it's less than a day",
when they choose to.

This records today as a day of the usual shape, asked at now (rounded down
to the minute) instead of at 23:59:59: the shared traffic questions, the
question list the detectors would send (empty for a pool with no fit yet),
the series counts, and the raw series of the last 24 hours up to now. It is
recorded into its own scratch workspace, never into the days of record:

    so-far/ws/                     the scratch workspace
    so-far/ws/cluster.yaml, recording.yaml, objective.yaml, shape.yaml,
              tiers.yaml, stalls.yaml, rules/, baselines/, cost-models/
                                   links to the workspace's own (so what is
                                   adopted later is seen through them); the
                                   folders are made in the workspace first
                                   when missing, so their links are always there
    so-far/ws/snapshots/<day>/     the capture, with so-far.json (the moment,
                                   the hours of data, who said go)
    so-far/ws/tool-state/          the detectors' own state for it (a fresh
                                   chain; the real state is never read or written)

The drafts fitted from it are written straight to the workspace's own
rules/drafts/ and baselines/<pool>/drafts/, never through the links (issue
#1). A scratch rules/, baselines/ or cost-models/ that is a real folder (an
older version wrote drafts into it when the workspace had no rules/ yet) is
moved back into the workspace's own, file by file, before the link is made.
Everything in the way is checked first, for all of them: a file the
workspace has already with other bytes, a file or link where a folder
belongs, or a workspace folder that leads back into scratch stops the
capture, and then nothing is moved and the last capture is kept.

Only the newest capture is kept: a new one clears the scratch snapshots and
state first. The daily run, the verdicts of record, replay and every check
read `snapshots/` only, so they never see it.

Fitting, the cost draft and baselines read it with `--so-far`
(`ascender rules onboard|cost-draft|baselines --so-far`). Run it once before
fitting (raw data), and again once the pool has its fit, baselines file and
cost model: the second capture also holds the rule pack's replies, and a
verdict is run on it in the scratch workspace, so baselines can be learned
and you see what the rules say about today so far.

**The go.** It reads a time window the daily run's pre-approval (A6) does
not cover, so it needs the owner's yes. The first form changes nothing: it
names the host, the day and the pools, and gives a short code (the first 12
characters of a sha256 over the cluster, the host, the day and the pools).
The second form records, with the owner's name and their words, which must
hold the code. Refused unattended. One `so-far-captured` event says who,
their words, the moment, the hours of data and how many requests were sent.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from ascender import ledger, unattended
from ascender.recorder import lists, rawdata, record
from ascender.recorder.model import Question
from ascender.recorder.prom import SafetyError
from detectors.core import files, scope

ROOT = Path("so-far")
INFO = "so-far.json"
SCHEMA = "so-far/1"
CAPTURED = "so-far-captured"
CODE_LEN = 12
#: The folders the scratch workspace links to; made in the workspace when missing.
FOLDERS = ("rules", "baselines", "cost-models")
#: What the scratch workspace links to in the workspace (a file only when there).
LINKS = ("cluster.yaml", "recording.yaml", "objective.yaml", "shape.yaml", "tiers.yaml",
         "stalls.yaml") + FOLDERS
#: The scratch workspace's own folders, cleared before each capture.
OWN = ("snapshots", "tool-state", "runs")
DETECTORS = Path(__file__).resolve().parents[2] / "detectors"


class SoFarError(ValueError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scratch(ws: Path) -> Path:
    return Path(ws) / ROOT / "ws"


def now_moment(now: Optional[datetime] = None) -> str:
    """Now, rounded down to the minute, as a moment."""
    t = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return t.replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(moment: str) -> datetime:
    return datetime.strptime(moment, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def latest(ws: Path) -> Optional[dict[str, Any]]:
    """The newest capture's so-far.json, with its folder (`snapshot`), or None."""
    root = scratch(ws) / "snapshots"
    found = sorted(root.glob(f"20*-*-*/{INFO}")) if root.is_dir() else []
    if not found:
        return None
    doc = json.loads(found[-1].read_text(encoding="utf-8"))
    return dict(doc, snapshot=str(found[-1].parent))


def need(ws: Path) -> tuple[Path, dict[str, Any]]:
    """(the scratch workspace, the newest capture) for a reader's --so-far,
    or SoFarError saying how to make one."""
    got = latest(ws)
    if got is None:
        raise SoFarError("there is no so-far capture yet; make one with `ascender record "
                         "so-far` (it shows what it would read and a short code)")
    return scratch(ws), got


def _host(ws: Path) -> str:
    from urllib.parse import urlsplit
    url = str((record.load_cluster(ws).get("prometheus") or {}).get("url") or "")
    return urlsplit(url).netloc or "(no prometheus.url in cluster.yaml)"


def plan(ws: Path, *, now: Optional[datetime] = None) -> dict[str, Any]:
    """What a capture would read, and its short code. Changes nothing."""
    ws = Path(ws)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    moment = now_moment(now)
    day = moment[:10]
    pools = list(cluster.pool_ids())
    host = _host(ws)
    sha = _sha(json.dumps({"cluster": cluster.cluster_id, "host": host, "day": day,
                           "pools": pools, "what": "so-far"}, sort_keys=True).encode())
    start = (_parse(moment) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%MZ")
    return {"day": day, "moment": moment, "from": start, "pools": pools, "host": host,
            "cluster_id": cluster.cluster_id, "sha256": sha, "code": sha[:CODE_LEN]}


#: A stray scratch folder to move back: (scratch folder, workspace folder,
#: the moves (from, to), the identical copies to drop).
_Back = tuple[Path, Path, list[tuple[Path, Path]], list[Path]]


def _in_the_way(src: Path, to: Path) -> Optional[Path]:
    """The first path between the workspace folder `src` and the file `to`
    that is there but is not a plain folder (a file or a link), or None."""
    q = src
    for part in to.relative_to(src).parts[:-1]:
        q = q / part
        if q.is_symlink() or (q.exists() and not q.is_dir()):
            return q
        if not q.exists():
            return None
    return None


def _plan_back(dst: Path, src: Path) -> tuple[list[tuple[Path, Path]], list[Path], list[str]]:
    """What moving the scratch folder `dst` (a real folder where the link to
    `src` belongs) back into the workspace's own `src` would do: the moves,
    the identical copies to drop, and what is in the way. Changes nothing."""
    moves: list[tuple[Path, Path]] = []
    same: list[Path] = []
    clash: list[str] = []

    def unreadable(exc: OSError) -> None:
        clash.append(f"{exc.filename} cannot be read ({exc.strerror})")

    found: list[Path] = []
    for root, dirs, names in os.walk(dst, onerror=unreadable):
        # os.walk lists a link to a folder with the folders, and never enters it.
        found += [Path(root, n) for n in dirs if os.path.islink(os.path.join(root, n))]
        found += [Path(root, n) for n in names]
    for p in sorted(found):
        if p.is_symlink() or not p.is_file():
            clash.append(f"{p} is not a plain file")
            continue
        to = src / p.relative_to(dst)
        way = _in_the_way(src, to)
        if way is not None:
            clash.append(f"{p} (the workspace has {way}, which is not a folder)")
            continue
        if not (to.is_symlink() or to.exists()):
            moves.append((p, to))
            continue
        try:
            if to.is_symlink() or not to.is_file():
                clash.append(f"{p} (the workspace has {to} already)")
            elif os.path.samefile(p, to):
                clash.append(f"{p} is the same file as {to} (a hard link)")
            elif to.read_bytes() == p.read_bytes():
                same.append(p)
            else:
                clash.append(f"{p} (the workspace has {to} already, with other bytes)")
        except OSError as exc:
            clash.append(f"{p} or {to} cannot be read ({exc.strerror})")
    return moves, same, clash


def _check(sw: Path, ws: Path) -> list[_Back]:
    """Before a capture changes anything: what is in the way of linking the
    scratch workspace to the workspace (SoFarError naming all of it), or the
    stray scratch folders to move back. Changes nothing."""
    problems: list[str] = []
    backs: list[_Back] = []
    for name in OWN:
        if (sw / name).is_symlink():
            problems.append(f"{sw / name} is a link; a capture never clears a linked folder")
        elif (sw / name).exists() and not (sw / name).is_dir():
            problems.append(f"{sw / name} is not a folder; move it away first")
    scratch_ws = sw.resolve()
    for name in LINKS:
        src, dst = ws / name, sw / name
        if name in FOLDERS:
            if src.is_symlink() and not src.exists():
                problems.append(f"{src} is a link to {os.readlink(src)}, which is not there")
                continue
            if src.exists() and not src.is_dir():
                problems.append(f"{src} is not a folder")
                continue
            # A workspace folder must not lead into the scratch workspace (or
            # hold it): clearing or moving scratch would then change it too.
            s = src.resolve() if src.exists() else None
            if s is not None and (s == scratch_ws or scratch_ws in s.parents
                                  or s in scratch_ws.parents):
                problems.append(f"{src} leads into the scratch workspace {sw}; make it a "
                                "folder of its own")
                continue
        if dst.is_symlink() or not dst.exists():
            continue
        if not dst.is_dir():
            if name in FOLDERS:
                problems.append(f"{dst} is a file, not a link; move it away first")
            continue
        if name not in FOLDERS:
            problems.append(f"{dst} is a folder, not a link; move it away first")
            continue
        moves, same, clash = _plan_back(dst, src)
        if clash:
            problems.append(f"{dst} is a folder, not a link (an older version wrote drafts "
                            f"into it), and these cannot be moved back into {src}: "
                            + "; ".join(clash))
        else:
            backs.append((dst, src, moves, same))
    if problems:
        raise SoFarError("; ".join(problems) + ". Nothing was moved and the last capture is "
                         "kept; move or remove these by hand, then capture again")
    return backs


def _move_back(backs: list[_Back], out: Callable[[str], None]) -> None:
    """Move the stray scratch folders back into the workspace, as `_check`
    planned, then remove the emptied folders. Never overwrites. A failure part
    way (the disk, a permission) says what was moved and keeps the last
    capture; capturing again goes on from there, as what was moved is no
    longer in scratch. A move to another disk is a copy, then a removal."""
    done: list[Path] = []
    try:
        for dst, src, moves, same in backs:
            for p, to in moves:
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(p, to)          # `to` is not there (_check)
                done.append(to)
            for p in same:
                p.unlink()
            for d in sorted((d for d in dst.rglob("*") if d.is_dir()),
                            key=lambda d: len(d.parts), reverse=True):
                d.rmdir()
            dst.rmdir()
            if not (moves or same):
                out(f"  removed the empty folder {dst} an older version left")
                continue
            out(f"  moved {len(moves)} file(s) an older version left in {dst} back into {src}"
                + (f" ({len(same)} identical cop{'y' if len(same) == 1 else 'ies'} dropped)"
                   if same else ""))
    except OSError as exc:
        raise SoFarError(f"moving the older drafts back into the workspace stopped "
                         f"({exc.strerror}: {exc.filename}); moved so far: "
                         f"{', '.join(map(str, done)) or 'nothing'}. The last capture is "
                         "kept and the rest is still under so-far/ws/; fix that, then capture "
                         "again") from exc


def _link(sw: Path, ws: Path) -> None:
    for name in FOLDERS:
        (ws / name).mkdir(exist_ok=True)
    for name in LINKS:
        src, dst = ws / name, sw / name
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        if src.exists():
            dst.symlink_to(os.path.relpath(src, sw))


def prepare(ws: Path, *, out: Callable[[str], None] = lambda s: None) -> Path:
    """The scratch workspace, emptied of any older capture, linked to the
    workspace's config. Everything in the way is checked first, so a stop
    changes nothing. In scratch it removes only its own folders, by their own
    paths. In the workspace it only makes a missing rules/, baselines/ or
    cost-models/, and moves back the drafts an older version left in a
    scratch one (issue #1; never overwriting)."""
    ws = Path(ws).resolve()
    sw = scratch(ws)
    sw.mkdir(parents=True, exist_ok=True)
    _move_back(_check(sw, ws), out)
    for name in OWN:
        p = sw / name
        if p.is_dir():
            shutil.rmtree(p)
    _link(sw, ws)
    (sw / "snapshots").mkdir()
    return sw


def data_hours(snapshot: Path, moment: str, namespaces: Iterable[str]) -> Optional[float]:
    """Hours from the oldest raw point of these namespaces to the moment
    (at most 24), or None when the capture holds none."""
    wanted = set(namespaces)
    oldest: Optional[float] = None
    for f in sorted((Path(snapshot) / "series").glob("*/*.json.gz")):
        doc = json.loads(gzip.decompress(f.read_bytes()))
        body = doc.get("body", doc) if isinstance(doc, dict) else {}
        for r in ((body or {}).get("data") or {}).get("result") or []:
            lab = r.get("metric") or {}
            if lab.get("namespace", lab.get("exported_namespace")) not in wanted and \
                    lab.get("exported_namespace") not in wanted:
                continue
            for t, _v in r.get("values") or []:
                oldest = float(t) if oldest is None else min(oldest, float(t))
    if oldest is None:
        return None
    hours = (_parse(moment).timestamp() - oldest) / 3600
    return round(min(24.0, max(hours, 1 / 60)), 2)


class _Counting:
    """The Prometheus client, counting the requests it sends."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.asked = inner, 0

    def ask(self, q: Question) -> Any:
        self.asked += 1
        return self.inner.ask(q)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def capture(ws: Path, *, digest: str, who: str, quote: str, client: Any = None,
            now: Optional[datetime] = None, environ: Optional[Mapping[str, str]] = None,
            build: Optional[Callable[[date, Path], list[Question]]] = None,
            run_verdict: bool = True, run_detect: Optional[Callable[..., Any]] = None,
            pause_s: float = 0.5, out: Callable[[str], None] = print) -> dict[str, Any]:
    """Record today so far into the scratch workspace, on the owner's yes.
    `build(day, scratch)` gives the question list (tests); by default the
    detectors' dry runs build it, as for a day of record."""
    unattended.refuse_if_set("reading today's data so far from Prometheus", environ)
    who = str(who or "").strip()
    if not who or who.lower() in ledger.NOT_A_PERSON or who.startswith("<"):
        raise SoFarError("say who gives the go (the person's name)")
    ws = Path(ws).resolve()
    p = plan(ws, now=now)
    want = str(digest or "").strip().lower()
    if len(want) < CODE_LEN or not p["sha256"].startswith(want):
        raise SoFarError(f"the short code for this capture is {p['code']}, the answer names "
                         f"{want or 'none'}; nothing was read. Show the owner what it reads "
                         "first (`ascender record so-far` without --digest)")
    if p["code"] not in str(quote or ""):
        raise SoFarError(f"the owner's words do not hold the short code ({p['code']}); a yes "
                         "names it")
    sw = prepare(ws, out=out)
    day, moment = p["day"], p["moment"]
    d = date.fromisoformat(day)
    own = client is None
    client = _Counting(client or record.client_from_workspace(sw))
    try:
        with lists.moment_override(day, moment):
            record.ask_traffic_first(day, sw, client=client, pause_s=pause_s, out=out)
            qs = build(d, sw) if build is not None else None
            lists.write_snapshot(d, sw, DETECTORS, questions=qs)
            m = record.record_day(day, sw, client=client, pause_s=pause_s, out=out)
            rawdata.export_day(sw, d, client=client, pause_s=pause_s, out=out)
    finally:
        if own:
            client.close()
    snap = sw / "snapshots" / day
    cluster = scope.load_cluster(ws / "cluster.yaml")
    hours = {pid: data_hours(snap, moment, [cluster.pool(pid).namespace])
             for pid in cluster.pool_ids()}
    verdict: Optional[str] = None
    if run_verdict:
        verdict = _verdict(sw, day, out, run_detect)
    info = {"schema": SCHEMA, "day": day, "moment": moment, "from": p["from"],
            "hours": hours, "pools": p["pools"], "who": who, "code": p["code"],
            "requests": client.asked,
            "not_collected": len(m.not_collected), "verdict": verdict}
    files.atomic_write_text(snap / INFO, json.dumps(info, indent=1, sort_keys=True) + "\n")
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        CAPTURED, who=who, source="chat", cluster_id=cluster.cluster_id, pool_id="_cluster",
        detail={"day": day, "moment": moment, "from": p["from"], "hours": hours,
                "short_code": p["code"], "sha256": p["sha256"], "quote": str(quote),
                "requests": client.asked,
                "host": p["host"], "snapshot": snap.relative_to(ws).as_posix()})])
    return dict(info, snapshot=str(snap))


def _verdict(sw: Path, day: str, out: Callable[[str], None],
             run_detect: Optional[Callable[..., Any]] = None) -> Optional[str]:
    """Run the detectors on the capture in the scratch workspace, for the
    pools that have their fit, baselines file and cost model. None when no
    pool has them yet (fit first, then capture again)."""
    from ascender import pool_state
    from ascender.snapshot import verdict as vd
    try:
        cluster = scope.load_cluster(sw / "cluster.yaml")
        watched = pool_state.watched(pool_state.pool_states(sw, cluster))
    except Exception as exc:  # noqa: BLE001 - a capture with no verdict is still a capture
        return f"not run: {exc}"
    if not watched:
        return "not run: no pool has its fit, baselines file and cost model yet"
    try:
        vd.run_verdict(sw, day, run_detect=run_detect)
    except Exception as exc:  # noqa: BLE001
        out(f"  the rules could not be run on it: {exc}")
        return f"failed: {exc}"
    return "ran"


def verdicts(ws: Path, pool: str) -> list[dict[str, Any]]:
    """The rule pack's verdicts on the newest capture, for one pool."""
    got = latest(ws)
    if got is None:
        return []
    p = Path(got["snapshot"]) / "verdict" / pool / "rule_pack" / "verdicts.json"
    if not p.is_file():
        return []
    return list(json.loads(p.read_text(encoding="utf-8")).get("verdicts") or [])


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _cmd(args: argparse.Namespace) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace)).resolve()
    try:
        if args.digest is None:
            if args.who or args.quote:
                print("STOPPED: --who and --quote go with --digest (the owner's yes)")
                return 2
            p = plan(ws)
            print(f"would read today's data so far from {p['host']}: the last 24 hours up to "
                  f"now ({p['from']} to {p['moment'][:16]}Z), for pool(s) "
                  f"{', '.join(p['pools'])}.")
            print("It is kept apart from the days of record (so-far/ws/), and only the newest "
                  "capture is kept.")
            print(f"short code: {p['code']}")
            print(f"nothing is read until the owner says yes with the code {p['code']}; then:")
            print(f"  ascender record so-far --digest {p['code']} --who <name> "
                  "--quote \"<their words>\"")
            return 0
        if args.who is None or args.quote is None:
            print("STOPPED: the owner's yes needs --who (their name) and --quote (their words, "
                  "with the code)")
            return 2
        got = capture(ws, digest=args.digest, who=args.who, quote=args.quote)
    except (SoFarError, unattended.Refused, scope.ScopeError, OSError, SafetyError,
            rawdata.StopExport) as exc:
        print(f"STOPPED: {exc}")
        return 2
    print(f"recorded today so far ({got['moment']}) into {got['snapshot']}")
    for pid, h in got["hours"].items():
        print(f"  pool {pid}: " + (f"{h:g} hours of data" if h is not None else
                                   "no raw data for its namespace"))
    print(f"  the rules: {got['verdict']}")
    print("next: `ascender rules onboard --pool P --so-far` to fit a pool from it, or "
          "`ascender rules baselines --pool P --so-far` once the rules ran on it")
    return 0


def register(sub: "argparse._SubParsersAction") -> None:
    q = sub.add_parser("so-far", help="record today's data so far (a fresh cluster), apart "
                                      "from the days of record, on the owner's yes")
    q.add_argument("--workspace", default=None)
    q.add_argument("--digest", default=None, help="the short code (12 characters)")
    q.add_argument("--who", default=None, help="the owner's name")
    q.add_argument("--quote", default=None, help="the owner's reply, word for word, with the "
                                                 "short code")
    q.set_defaults(func=_cmd)
