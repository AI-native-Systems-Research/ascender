"""`ascender record so-far`: today's data so far, for a fresh cluster.

    ascender record so-far [--workspace W]
    ascender record so-far approve [--workspace W] --digest CODE --who NAME --quote "..."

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
    so-far/ws/.last/               the last capture, while a new one is recorded
                                   (.last.part/ while it is moved there,
                                   .last.back/ while it is moved back)

The drafts fitted from it are written straight to the workspace's own
rules/drafts/ and baselines/<pool>/drafts/, never through the links (issue
#4). Everything in the way is checked before a capture changes anything, and
the preview runs the same check: a so-far/ or so-far/ws that is a link (its
clearing would delete what it leads to), a scratch rules/, baselines/ or
cost-models/ that is a real folder (an older version wrote so-far drafts into
a real rules/ when the workspace had none yet), a file or a broken link where
a workspace folder belongs, a workspace folder that leads into scratch, or a
folder that a capture must clear or make something in but cannot (its
permissions). Any of them stops the capture, and any last capture is kept. A
capture never moves anything into the workspace itself: for a stray folder
the stop gives the mv that keeps each draft, names each file that is not a
draft (it would be live in the workspace, and rm -r deletes it), and then
the rm -r, once a second look gives no mv.

Only the newest capture is kept. A new one first moves the last one into
so-far/ws/.last/, and removes it only once its own so-far.json is written;
a capture that stops part way (a read or a write that fails, or Ctrl-C)
removes what it wrote and puts the last one back (issue #21). A capture
that is killed leaves the last one aside, and the next capture puts it
back (or removes it, when the killed one was whole) before anything else.
The daily run, the verdicts of record, replay and every check read
`snapshots/` only, so they never see it.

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
The second form records, with the owner's name and their words. The agent
passes the code with `--digest`; the owner's words need not hold it (issue
#418, `ascender/owner_words.py`). The yes has its own first words,
`record so-far approve`, so a rule in the agent tool can ask before it
runs; the old form, `--digest` without `approve`, reads nothing. Refused unattended. One `so-far-captured` event says who,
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

from ascender import ledger, progress, unattended
from ascender.recorder import lists, pace, rawdata, record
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
#: The scratch workspace's own folders, the capture itself.
OWN = ("snapshots", "tool-state", "runs")
#: Where the last capture waits while a new one is recorded (in so-far/ws).
LAST = ".last"
#: Where it is moved first; renamed to LAST once all of it is there.
LAST_PART = ".last.part"
#: Where it is moved back from, once what a stopped capture wrote is removed.
LAST_BACK = ".last.back"
#: What a capture that stopped or was killed part way can leave in so-far/ws.
LEFT = (LAST_PART, LAST, LAST_BACK)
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


def _not_a_folder_on_the_way(ws: Path, to: Path) -> Optional[Path]:
    """The first path from `to`'s folder up to the workspace that is there
    but is not a folder (a file or a broken link), or None."""
    for q in [to.parent, *to.parent.parents]:
        if q == ws:
            return None
        if os.path.lexists(q) and not q.is_dir():
            return q
    return None


def _stranded(dst: Path, sw: Path, ws: Path) -> str:
    """What to do about the scratch folder `dst`, a real folder where a link
    belongs: the mv that keeps each draft in it (first), each file that is not
    a draft (it would be live in the workspace, and `rm -r` deletes it), what
    cannot be read, and then the rm -r that removes the folder, once a second
    look gives no mv (a move that failed would leave its draft to rm -r)."""
    import shlex

    def rel(p: Path) -> str:
        return shlex.quote(p.relative_to(ws).as_posix())

    # Where a draft sits: rules/drafts/<draft>, baselines/<pool>/drafts/<draft>.
    drafts_at = {"rules": 0, "baselines": 1}.get(dst.name)
    keep: list[Path] = []
    other: list[Path] = []
    unread: list[Path] = []
    found: list[Path] = []
    for root, dirs, names in os.walk(dst, onerror=lambda e: unread.append(Path(e.filename))):
        found += [Path(root, n) for n in dirs + names]
    for p in sorted(found):
        parts = p.relative_to(dst).parts
        in_drafts = drafts_at is not None and len(parts) > drafts_at + 1 \
            and parts[drafts_at] == "drafts"
        if in_drafts:
            if len(parts) == drafts_at + 2:
                keep.append(p)                  # one draft: a folder or file in drafts/
        elif not (p.is_dir() and not p.is_symlink()):
            other.append(p)
    lines = [f"{rel(dst)} is a real folder where a link to {dst.name}/ belongs"
             + (" (an older version wrote so-far drafts into it)." if keep else ".")
             + f" From {ws}:"]
    # A workspace drafts folder that leads back into scratch (a workaround for
    # issue #4) would make each draft look kept already, and rm -r would then
    # delete the only copy.
    scratch_ws = sw.resolve()
    into = sorted({(ws / p.relative_to(sw)).parent for p in keep
                   if (ws / p.relative_to(sw)).parent.resolve().is_relative_to(scratch_ws)})
    lines += [f"      {rel(p)} cannot be read; check its permissions" for p in unread]
    lines += [f"      {rel(q)} in the workspace leads into so-far/ws; make it a folder of "
              "its own" for q in into]
    if unread or into:
        lines.append(f"    then look inside {rel(dst)} again before you remove it")
        return "\n".join(lines)
    if keep:
        lines.append("    to keep its drafts, first:")
    for p in keep:
        to = ws / p.relative_to(sw)
        way = _not_a_folder_on_the_way(ws, to)
        if os.path.lexists(to):
            lines.append(f"      {rel(p)}: the workspace has {rel(to)} already; compare them "
                         "and keep the one you want there")
        elif way is not None:
            lines.append(f"      {rel(p)}: {rel(way)} in the workspace is not a folder, so it "
                         "cannot go there")
        else:
            lines.append(f"      mkdir -p {rel(to.parent)} && mv -n {rel(p)} {rel(to.parent)}/")
    if other:
        lines.append("    these are not drafts: in the workspace they would be live, and "
                     "`rm -r` deletes them, so look at each first:")
        lines += [f"      {rel(p)}" for p in other]
    if keep:
        lines.append(f"    then run `ascender record so-far` again; once it gives no mv here, "
                     f"remove it: rm -r {rel(dst)}")
        lines.append("    (a draft not kept can be made again with `ascender rules "
                     "onboard|cost-draft|baselines --pool P --so-far`)")
    else:
        lines.append(f"    then remove it: rm -r {rel(dst)}")
    return "\n".join(lines)


_W_X = os.W_OK | os.X_OK
#: The seeds folder in tool-state (ascender/snapshot/seeds.py SEEDS).
SEEDS = "_seeds"


def _frozen_seed(top: Path, p: Path) -> bool:
    """A seed folder in `top` that a capture made and froze: in a `_seeds`
    folder (snapshot/seeds.py makes each seed read-only), readable, and ours,
    so clearing makes it writable first (`_rmtree`)."""
    try:
        return SEEDS in p.relative_to(top).parts and p.stat().st_uid == os.getuid() \
            and os.access(p, os.R_OK | os.X_OK)
    except (OSError, ValueError):
        return False


def _rmtree(top: Path) -> None:
    """Remove `top`, after making its frozen seed folders writable."""
    for root, dirs, _ in os.walk(top):
        for d in dirs:
            q = Path(root, d)
            if not q.is_symlink() and not os.access(q, _W_X) and _frozen_seed(top, q):
                q.chmod(0o700)
    shutil.rmtree(top)


def _uncleared(top: Path) -> list[Path]:
    """The folders in `top` (itself too) that clearing it could not empty:
    each must be readable, writable and searchable, or be a frozen seed
    (`_frozen_seed`). Links are not followed."""
    need = os.R_OK | _W_X
    if not os.access(top, need):
        return [top]
    out: list[Path] = []
    for root, dirs, _ in os.walk(top, onerror=lambda e: out.append(Path(e.filename))):
        bad = [d for d in dirs if not Path(root, d).is_symlink()
               and not os.access(Path(root, d), need)
               and not _frozen_seed(top, Path(root, d))]
        out += [Path(root, d) for d in bad]
        dirs[:] = [d for d in dirs if d not in bad]
    return out


def blockers(ws: Path) -> list[str]:
    """What is in the way of clearing and linking the scratch workspace, each
    with what to do. Empty when a capture can go ahead. Changes nothing."""
    try:
        return _blockers(Path(ws).resolve())
    except PermissionError as exc:          # Python 3.11 and 3.12 raise it from is_dir()
        return [f"{exc.filename} cannot be looked at; check its permissions and those of "
                "the folders it is in"]


def _blockers(ws: Path) -> list[str]:
    sw = scratch(ws)
    # The scratch workspace must be a folder of its own in the workspace:
    # clearing a linked one would delete what it leads to (even the days of
    # record, through so-far/ws -> the workspace).
    for q in (ws / ROOT, sw):
        if q.is_symlink():
            return [f"{q} is a link; remove the link (a capture makes the folder)"]
        if os.path.lexists(q) and not q.is_dir():
            return [f"{q} is not a folder; move it away (a capture makes the folder)"]
    problems: list[str] = []
    # What is missing in the workspace (made there before anything is moved).
    missing: list[str] = [] if (ws / ROOT).is_dir() else [str(ROOT)]
    # A capture makes so-far/ws when missing, then moves the last capture
    # aside and relinks in it: a folder that does not let it would stop it
    # part way.
    if (ws / ROOT).is_dir() and not os.access(ws / ROOT, os.X_OK if sw.is_dir() else _W_X):
        problems.append(f"{ws / ROOT} cannot be written to; check its permissions")
    if sw.is_dir() and not os.access(sw, _W_X):
        problems.append(f"{sw} cannot be written to; check its permissions")
    for name in OWN:
        p = sw / name
        if p.is_symlink():
            problems.append(f"{p} is a link; a capture never clears a linked folder, so "
                            "remove the link")
        elif p.exists() and not p.is_dir():
            problems.append(f"{p} is not a folder; move it away first")
        elif p.is_dir():
            problems += [f"{q} cannot be emptied, and a capture removes it once a new one "
                         "is whole; check its permissions" for q in _uncleared(p)]
    for last in (sw / name for name in LEFT):
        if last.is_symlink():
            problems.append(f"{last} is a link; a capture never clears a linked folder, so "
                            "remove the link")
        elif os.path.lexists(last) and not last.is_dir():
            problems.append(f"{last} is not a folder; move it away first")
        elif last.is_dir():
            problems += [f"{q} cannot be emptied, and a capture may remove it; check its "
                         "permissions" for q in _uncleared(last)]
    for name in LINKS:
        dst = sw / name
        if name not in FOLDERS and os.path.lexists(dst) and not (dst.is_symlink()
                                                                 or dst.is_file()):
            problems.append(f"{dst} is not a link; move it away first")
    scratch_ws = sw.resolve()
    for name in FOLDERS:
        src, dst = ws / name, sw / name
        if src.is_symlink() and not src.exists():
            problems.append(f"{src} is a link to {os.readlink(src)}, which is not there; "
                            "remove the link (a capture makes the folder)")
            continue
        if src.exists():
            if not src.is_dir():
                problems.append(f"{src} is not a folder; move it away (a capture makes the "
                                "folder)")
                continue
            # A workspace folder must not lead into the scratch workspace (or
            # hold it): clearing scratch would then change it too.
            s = src.resolve()
            if s.is_relative_to(scratch_ws) or scratch_ws.is_relative_to(s):
                problems.append(f"{src} leads into the scratch workspace {sw}; make it a "
                                "folder of its own")
                continue
        else:
            missing.append(name)
        if dst.is_symlink() or not dst.exists():
            continue
        if not dst.is_dir():
            problems.append(f"{dst} is not a link; move it away first")
            continue
        problems.append(_stranded(dst, sw, ws))
    if missing and not os.access(ws, _W_X):
        problems.append(f"{ws} cannot be written to, so {', '.join(missing)} cannot be made "
                        "there; check its permissions")
    return problems


def _link(sw: Path, ws: Path) -> None:
    for name in LINKS:
        src, dst = ws / name, sw / name
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        if src.exists():
            dst.symlink_to(os.path.relpath(src, sw))


def prepare(ws: Path) -> Path:
    """The scratch workspace, its last capture moved into `.last/`, linked to
    the workspace's config. Everything in the way (`blockers`) is checked
    first, and the workspace's folders are made before anything is moved, so
    a stop keeps any last capture. `capture` removes `.last/` once the new
    capture is whole, or puts it back when it stops; a `.last/`,
    `.last.part/` or `.last.back/` left by a capture that was killed is dealt
    with first (`_recover`). In scratch it
    also removes its old links, and a plain file where a link to a config
    file belongs. In the workspace it only makes a missing rules/,
    baselines/ or cost-models/ (issue #4)."""
    ws = Path(ws).resolve()
    sw = scratch(ws)
    problems = blockers(ws)
    if problems:
        raise SoFarError("nothing was changed, and any last capture is kept, because of:\n"
                         + "\n".join(f"  - {p}" for p in problems) + "\nThen capture again.")
    try:
        sw.mkdir(parents=True, exist_ok=True)
        for name in FOLDERS:
            (ws / name).mkdir(exist_ok=True)
    except OSError as exc:
        raise SoFarError(f"could not make {exc.filename} ({exc.strerror}); nothing was "
                         "moved, and any last capture is kept") from exc
    try:
        _recover(sw)
    except OSError as exc:
        raise SoFarError(f"an earlier capture that stopped part way left {_left(sw)}, and "
                         f"dealing with it stopped ({exc.strerror}: {exc.filename}); nothing "
                         "else was changed; fix that, then capture again") from exc
    try:
        _set_aside(sw)
    except OSError as exc:
        undo = ""
        try:
            _undo_part(sw)
        except OSError as again:
            undo = f", and moving it back stopped too ({again.strerror}: {again.filename})"
        raise SoFarError(f"setting the last capture aside stopped ({exc.strerror}: "
                         f"{exc.filename}){undo}; {_where_last(sw)}; fix that, then capture "
                         "again") from exc
    try:
        _link(sw, ws)
        (sw / "snapshots").mkdir()
    except OSError as exc:
        _put_back(sw, exc)
        raise SoFarError(f"linking the scratch workspace stopped ({exc.strerror}: "
                         f"{exc.filename}), and any last capture is kept; fix that, then "
                         "capture again") from exc
    return sw


def _complete(sw: Path) -> bool:
    """Whether the scratch workspace holds a whole capture (its so-far.json)."""
    root = sw / "snapshots"
    return root.is_dir() and any(root.glob(f"20*-*-*/{INFO}"))


def _left(sw: Path) -> str:
    """The folders a stopped capture left in scratch, by path."""
    found = [str(sw / name) for name in LEFT if (sw / name).is_dir()]
    return ", ".join(found) or "nothing"


def _waiting(sw: Path) -> list[Path]:
    """Where the last capture waits to be put back: a `.last/` next to a
    whole capture is not one (that capture is the newest, `.last/` is old)."""
    return [sw / name for name in LEFT
            if (sw / name).is_dir() and not (name == LAST and _complete(sw))]


def _where_last(sw: Path) -> str:
    waiting = _waiting(sw)
    if waiting:
        return (f"the last capture is in {', '.join(map(str, waiting))}, and the next "
                "capture puts it back first")
    return "any last capture is kept"


def _why(exc: BaseException) -> str:
    """An exception in a few words (Ctrl-C has no message of its own)."""
    return str(exc) or type(exc).__name__


def _set_aside(sw: Path) -> None:
    """Move the last capture (the scratch workspace's own folders) into
    `.last/`, where it stays until a new capture is whole. They are moved
    into `.last.part/` first, so a `.last/` always holds all of it."""
    part = sw / LAST_PART
    part.mkdir()
    for name in OWN:
        if (sw / name).is_dir():
            os.replace(sw / name, part / name)
    os.replace(part, sw / LAST)


def _undo_part(sw: Path) -> None:
    """Move back what a set-aside that stopped part way had moved. Nothing
    new has been written yet, so nothing is removed."""
    _move_back(sw, sw / LAST_PART)


def _move_back(sw: Path, src: Path) -> None:
    """Move each of the scratch workspace's own folders back from `src`
    (one that is not there already), then remove the empty `src`."""
    if not src.is_dir():
        return
    for name in OWN:
        if (src / name).is_dir() and not os.path.lexists(sw / name):
            os.replace(src / name, sw / name)
    src.rmdir()


def _put_back_now(sw: Path) -> None:
    """Remove what a stopped capture wrote, then move the last capture back.
    `.last/` is renamed `.last.back/` once nothing new is left, so a
    `.last.back/` only ever holds the last capture: a stop part way leaves
    it for the next capture to finish moving back, with nothing removed."""
    if (sw / LAST).is_dir():
        for name in OWN:
            if (sw / name).is_dir():
                _rmtree(sw / name)
        os.replace(sw / LAST, sw / LAST_BACK)
    _move_back(sw, sw / LAST_BACK)


def _put_back(sw: Path, cause: BaseException) -> None:
    """`_put_back_now`, after a capture stopped on `cause`. SoFarError (from
    `cause`) when that stops too, saying where the last capture is."""
    try:
        _put_back_now(sw)
    except OSError as exc:
        raise SoFarError(f"the capture stopped ({_why(cause)}), and putting the last "
                         f"capture back stopped too ({exc.strerror}: {exc.filename}); "
                         f"{_where_last(sw)}") from cause


def _drop_last(sw: Path, out: Callable[[str], None]) -> None:
    """Remove the last capture once the new one is whole. A stop here does
    not undo the new capture; the next capture tries again."""
    try:
        if (sw / LAST).is_dir():
            _rmtree(sw / LAST)
    except OSError as exc:
        out(f"  the last capture could not be removed from {sw / LAST} ({exc.strerror}); "
            "the next capture removes it")


def _recover(sw: Path) -> None:
    """What a capture killed part way left, dealt with before a new one: a
    `.last.part/` (set aside part way) and a `.last.back/` (put back part
    way) are moved back, and nothing in them is removed. A `.last/` is
    removed when the scratch workspace holds a whole capture (the new one
    was whole), else put back."""
    _undo_part(sw)
    _move_back(sw, sw / LAST_BACK)
    if not (sw / LAST).is_dir():
        return
    if _complete(sw):
        _rmtree(sw / LAST)
    else:
        _put_back_now(sw)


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
    """The Prometheus client, counting the requests it sends (under a lock:
    the raw data export may send several at once)."""

    def __init__(self, inner: Any) -> None:
        import threading
        self.inner, self.asked = inner, 0
        self._lock = threading.Lock()

    def ask(self, q: Question) -> Any:
        with self._lock:
            self.asked += 1
        return self.inner.ask(q)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def capture(ws: Path, **kwargs: Any) -> dict[str, Any]:
    """Record today so far into the scratch workspace, on the owner's yes
    (the arguments are `_capture`'s). Progress lines go to stderr while it
    reads (#424)."""
    with progress.running():
        return _capture(ws, **kwargs)


def _capture(ws: Path, *, digest: Optional[str] = None, who: str = "", quote: str = "",
            client: Any = None, now: Optional[datetime] = None,
            environ: Optional[Mapping[str, str]] = None,
            build: Optional[Callable[[date, Path], list[Question]]] = None,
            run_verdict: bool = True, run_detect: Optional[Callable[..., Any]] = None,
            pause_s: float = 0.5, out: Callable[[str], None] = print,
            covered_by: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Record today so far into the scratch workspace, on the owner's yes.
    `build(day, scratch)` gives the question list (tests); by default the
    detectors' dry runs build it, as for a day of record. The bootstrap fast
    path passes `covered_by` (its read yes, which covers this capture in
    place of the so-far code)."""
    unattended.refuse_if_set("reading today's data so far from Prometheus", environ)
    who = str(who or "").strip()
    if not who or who.lower() in ledger.NOT_A_PERSON or who.startswith("<"):
        raise SoFarError("say who gives the go (the person's name)")
    ws = Path(ws).resolve()
    try:
        parallel = pace.workspace_parallel(ws)      # before anything is moved or read
    except pace.PaceError as exc:
        raise SoFarError(f"{exc}; nothing was read") from None
    p = plan(ws, now=now)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    from ascender.bootstrap import fastscope
    fastscope.gate_read(ws, "reading today's data so far",
                   host=p["host"], namespaces=[pool.namespace for pool in cluster.pools],
                   covered_by=covered_by, now=now, environ=environ)
    has_code = None
    if covered_by is None:
        from ascender import owner_words
        want = str(digest or "").strip().lower()
        if len(want) < CODE_LEN or not p["sha256"].startswith(want):
            raise SoFarError(f"the short code for this capture is {p['code']}, the answer names "
                             f"{want or 'none'}; nothing was read. Show the owner what it reads "
                             "first (`ascender record so-far`, without approve)")
        has_code = owner_words.check(p["code"], quote, SoFarError)
    else:
        quote = f"covered by the fast-path read yes ({covered_by.get('detail', {}).get('short_code')})"
    sw = prepare(ws)
    day, moment = p["day"], p["moment"]
    d = date.fromisoformat(day)
    snap = sw / "snapshots" / day
    # The last capture waits in .last/ until this one's so-far.json is
    # written; any stop before that puts it back (issue #21).
    try:
        own = client is None
        client = _Counting(client or record.client_from_workspace(sw))
        try:
            with lists.moment_override(day, moment):
                progress.step(f"today so far ({day}): questions")
                record.ask_traffic_first(day, sw, client=client, pause_s=pause_s, out=out)
                qs = build(d, sw) if build is not None else None
                lists.write_snapshot(d, sw, DETECTORS, questions=qs)
                m = record.record_day(day, sw, client=client, pause_s=pause_s, out=out)
                progress.step(f"today so far ({day}): raw data")
                rawdata.export_day(sw, d, client=client, pause_s=pause_s, out=out,
                                   parallel=parallel)
        finally:
            if own:
                client.close()
        cluster = scope.load_cluster(ws / "cluster.yaml")
        hours = {pid: data_hours(snap, moment, [cluster.pool(pid).namespace])
                 for pid in cluster.pool_ids()}
        verdict: Optional[str] = None
        if run_verdict:
            progress.step(f"today so far ({day}): verdict run")
            verdict = _verdict(sw, day, out, run_detect)
        info = {"schema": SCHEMA, "day": day, "moment": moment, "from": p["from"],
                "hours": hours, "pools": p["pools"], "who": who, "code": p["code"],
                "requests": client.asked,
                "not_collected": len(m.not_collected), "verdict": verdict}
        files.atomic_write_text(snap / INFO, json.dumps(info, indent=1, sort_keys=True) + "\n")
    except BaseException as exc:
        _put_back(sw, exc)
        raise
    # The new capture is whole from here: a stop no longer puts the last one
    # back. The event goes first, so the owner's yes is kept even if removing
    # a big last capture is cut short.
    got = dict(info, snapshot=str(snap))
    detail = {"day": day, "moment": moment, "from": p["from"], "hours": hours,
              "short_code": p["code"], "sha256": p["sha256"], "quote": str(quote),
              "requests": client.asked,
              "host": p["host"], "snapshot": snap.relative_to(ws).as_posix()}
    if covered_by is None:
        detail["reply_has_code"] = has_code
    try:
        ledger.append(ledger.workspace_events(ws), [ledger.make(
            CAPTURED, who=who, source="chat", cluster_id=cluster.cluster_id,
            pool_id="_cluster", detail=detail)])
    except (OSError, ValueError) as exc:
        got["not_logged"] = _why(exc)
    _drop_last(sw, out)
    return got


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
    from ascender.bootstrap.fastscope import FastError
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace)).resolve()
    why = pace.parallel_refusal(ws)
    if why:
        print(f"STOPPED: {why}")
        return 2
    from ascender import owner_words
    approve = owner_words.is_yes(args)
    if not approve and args.digest is not None:
        print(owner_words.old_form("ascender record so-far"))
        return 2
    try:
        if not approve:
            if args.who or args.quote:
                print("STOPPED: --who and --quote go with `ascender record so-far approve` "
                      "(the owner's yes)")
                return 2
            p = plan(ws)
            print(f"would read today's data so far from {p['host']}: the last 24 hours up to "
                  f"now ({p['from']} to {p['moment'][:16]}Z), for pool(s) "
                  f"{', '.join(p['pools'])}.")
            print(f"Requests go {pace.words(parallel=pace.workspace_parallel(ws))}. "
                  "It is kept apart from the days of record "
                  "(so-far/ws/), and only the newest capture is kept.")
            stops = blockers(ws)
            if stops:
                print("A capture now would stop before it changes anything, until these are "
                      "fixed:")
                for line in stops:
                    print(f"  - {line}")
            print(f"short code: {p['code']}")
            print(f"nothing is read until the owner says yes (the agent passes {p['code']} "
                  "with --digest; their reply need not hold it). Then:")
            print(f"  ascender record so-far approve --digest {p['code']} --who <name> "
                  "--quote \"<their words>\"")
            return 0
        if args.digest is None or args.who is None or args.quote is None:
            print("STOPPED: the owner's yes needs --digest (the short code), --who (their name) "
                  "and --quote (their words; they need not hold the code)")
            return 2
        got = capture(ws, digest=args.digest, who=args.who, quote=args.quote)
    except (SoFarError, FastError, unattended.Refused, scope.ScopeError, OSError, SafetyError,
            rawdata.StopExport) as exc:
        print(f"STOPPED: {exc}")
        if approve:
            print(f"  {_kept(ws)}")
        return 2
    print(f"recorded today so far ({got['moment']}) into {got['snapshot']}")
    print(owner_words.WARNING)
    if got.get("not_logged"):
        print(f"  but the {CAPTURED} event (who said go, and their words) could not be "
              f"written to the workspace's events: {got['not_logged']}")
    for pid, h in got["hours"].items():
        print(f"  pool {pid}: " + (f"{h:g} hours of data" if h is not None else
                                   "no raw data for its namespace"))
    print(f"  the rules: {got['verdict']}")
    print("next: `ascender rules onboard --pool P --so-far` to fit a pool from it, or "
          "`ascender rules baselines --pool P --so-far` once the rules ran on it")
    return 0


def _kept(ws: Path) -> str:
    """What a stopped capture left: the last capture, or where it waits."""
    try:
        waiting = _waiting(scratch(ws))
        if waiting:
            return (f"the last capture is in {', '.join(map(str, waiting))}; the next "
                    "capture puts it back first")
        got = latest(ws)
    except (OSError, ValueError) as exc:
        return f"the last capture could not be read ({_why(exc)})"
    if got is not None:
        return f"the last capture ({got['moment']}) is kept"
    return "there was no earlier capture"


def register(sub: "argparse._SubParsersAction") -> None:
    from ascender import owner_words
    q = sub.add_parser("so-far", help="record today's data so far (a fresh cluster), apart "
                                      "from the days of record, on the owner's yes")
    owner_words.add_approve(q)
    q.add_argument("--workspace", default=None)
    q.add_argument("--digest", default=None, help="the short code (12 characters), with approve")
    q.add_argument("--who", default=None, help="the owner's name")
    q.add_argument("--quote", default=None, help="the owner's reply, word for word (it need "
                                                 "not hold the short code)")
    q.set_defaults(func=_cmd)
