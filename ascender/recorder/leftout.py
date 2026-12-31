"""`ascender record left-out`: what a recorded day's list left out because
cluster.yaml was wrong then, and fetching it with the owner's go
(owner, 2026-12-02).

    ascender record left-out --pool P --from D [--to D] [--show]
    ascender record left-out --pool P --from D [--to D] --confirm --who NAME
                             [--max-requests N] [--pause S]

Why. A day's question list is built once, from cluster.yaml as it was that
day. When cluster.yaml was wrong then (a namespace counted as holding
several pools, so the pool's GPU questions could not be scoped), the day was
recorded without those questions, and it is complete all the same: the
daily run never asks it again (daily.days_due), and `record backfill`
(decision R23) refuses a pool the day was recorded for.

**1. What a day left out** (`find`). Offline, reads only. For one pool and
one recorded day, the pool's list is built twice with today's code and
facts and the day's own saved traffic replies, the same way the daily run
builds it (lists._build): once with today's cluster.yaml, and once with the
cluster.yaml the day was listed with (config-used/cluster/cluster.yaml).
Two builds of the same code, so only what cluster.yaml changed counts: a
rule or tool changed since the day is in both and cancels out.

A question of today's build is left out when it reads a metric, for the
pool, that the day's own build does not read, and its text is not in the
day's list. Metrics, not texts: today's cluster.yaml also scopes the pool's
other questions differently (its namespace alone, another EPP), and those
the day asked in its own words; they are not asked again. The raw metrics
left out are the left-out questions' metrics that the day's saved series
count for the namespace never asked about.

Each says why when the day's stored variables say so (snapshot.json
`pools[].variables.unavailable`, else variables.json): a variable not
available that day whose value today is in the question's text. Otherwise:
"the day's own cluster.yaml does not ask it" (a question a tool skips when
a variable is missing, without naming the variable).

**2. Preview, then fetch with the owner's go** (`plan`, `fetch`). Without
`--confirm` it only prints how many GET requests it would send, per day,
and sends nothing. With `--confirm` it asks only the left-out questions and
exports only the left-out raw series, one request at a time, through the
recorder's GET-only client, with the usual pause and slow-down rules
(rawdata: a slow request or a token turned down stops the run, three
failures stop the namespace), and never more than `--max-requests`
(default: the preview's count). A day Prometheus no longer holds (the
newest retention probe) is "not held", never zero. Safe to run twice: what
is saved is skipped. These are new reads on past days, so it is the
owner's call (A6): refused unattended (ASCENDER_UNATTENDED), never given
under the standing rule (it is not on its list, and `ascender` or
`standing-rule` is not a person), and the owner's name is required.

**3. The day's record.** Nothing the day already holds changes: its
questions.jsonl, replies/, variables, series count and chunks stay as they
are. New files only, beside them:

    left-out/replies.jsonl              one reply per left-out question (newest wins)
    left-out/errors.jsonl               every failed reply ever seen
    left-out/series-count.<ns>.<pool>.json  the series count of the pool's left-out
                                        metrics (series-count.<pool>.json when the
                                        day exports one namespace; a run before
                                        2026-12-22 saved it per namespace only,
                                        and that file is still read)
    series/<metric>/<HHMM>[.<ns>].json.gz   the left-out raw series, named as the
                                        day names its other chunks
    left-out/record.json                every run: who, when, the cluster.yaml
                                        sha256, the questions and metrics added
                                        and why, the requests sent, and the files
                                        added or changed, with their sha256

plus lines added to export.jsonl, as every export does. And an event,
`day-left-out-fetched`, in the workspace's events.jsonl.

The replies stay out of replies/ on purpose. The detectors read every
`replies/*.jsonl` of a day (detectors.core.replies.SnapshotClient), and
`ascender snapshot check` reruns the day's verdict from them: a reply added
there could change the rerun (a real run asked a question the list missed,
and found it "not recorded"), and the check would say the day changed.
Using the added replies for a verdict is the owner's choice (re-judging
those days). The raw series go where the day's
other chunks are: no detector reads them in a verdict run, and goals,
findings and rules read them like any chunk.

**Fingerprints.** Before the first request for a day, its files must match
snapshot.json's fingerprints (`manifest.verify`): a day changed by hand is
refused, so a back-fill never blesses that change. After the writes, the
recorder's manifest.json and snapshot.json get their file lists renewed
(as the R23 back-fill does), so `ascender snapshot check` finds every file
as fingerprinted; a later change is still caught. left-out/record.json
keeps the digest of the file list before the run and each file it added or
changed, and `check` (called by `ascender snapshot check`) reads it again:
a file that no longer matches its back-fill record is a problem too.

**Judging those days again** is not done, by the owner's choice
(2026-12-02: don't re-judge them). The back-filled
days keep their verdicts of record, and the real state keeps its history.
The added data is evidence for whoever reads it (the raw series like any
chunk; the replies only from left-out/).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from ascender.recorder import lists, pace, rawdata, record
from ascender.recorder.model import Question, Reply
from detectors.core import cli_args

FOLDER = "left-out"
RECORD = "record.json"
REPLIES = "replies.jsonl"
ERRORS = "errors.jsonl"
SCHEMA = "left-out/1"
EVENT = "day-left-out-fetched"
COUNT_LABEL = "left_out.series_count"
DECIDED = "owner, 2026-12-02"
WHAT = "fetching the data a recorded day left out (new reads on past days, A6)"
#: Names that are never the owner: an approval under the standing rule names
#: `ascender` (standing_rule.WHO), and the loop's own sources are not people.
NOT_THE_OWNER = ("ascender", "standing-rule", "tick", "agent")
#: The default builder's name for the build with the day's own cluster.yaml.
THEN, NOW = "then", "now"

#: build(day, workspace, base_cluster, pool) -> the pool's part of the day's
#: list built that way (base_cluster None: the workspace's cluster.yaml).
#: Raises LeftOutSkip when it cannot be built.
Builder = Callable[[date, Path, Optional[Path], str], list[Question]]


class LeftOutRefused(ValueError):
    """The whole command is refused (an undeclared pool, no person named)."""


class LeftOutSkip(RuntimeError):
    """One day is skipped, with why."""


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _files_digest(files: Mapping[str, str]) -> str:
    return _sha(json.dumps(dict(files), sort_keys=True, separators=(",", ":")).encode())


def metric_names(query: str) -> set[str]:
    """Every metric a question reads (the same reading as the export's
    rawdata.detector_metrics)."""
    return {m.group(1) for m in rawdata._SELECTOR.finditer(query)
            if m.group(1) not in rawdata._NOT_METRICS}


def _reads(qs: Iterable[Question]) -> set[str]:
    return {n for q in qs for n in metric_names(q.query)}


_COUNT_NAMES = re.compile(r'__name__=~"\^\(([^"]*)\)\$"')


def counted_names(query: str) -> set[str]:
    """The metric names a saved series count asked about (rawdata.count_query)."""
    out: set[str] = set()
    for group in _COUNT_NAMES.findall(query or ""):
        for name in group.split("|"):
            out.add(re.sub(r"\\(.)", r"\1", name))
    return out


def _held_names(folder: Path, namespace: str) -> Optional[set[str]]:
    """The names the day's own series count for the namespace asked about,
    or None when the day saved none."""
    p = rawdata.count_files(folder).get(namespace)
    if p is None:
        return None
    doc = json.loads(p.read_text(encoding="utf-8"))
    return counted_names(str((doc.get("question") or {}).get("query") or ""))


def _qualified(folder: Path, namespace: str) -> bool:
    """The day names its chunks with the namespace (several namespaces)."""
    p = rawdata.count_files(folder).get(namespace)
    return p is None or p.name != "series-count.json"


def count_file(folder: Path, namespace: str, qualified: bool,
               pool: Optional[str] = None) -> Path:
    """Where the left-out series count is saved. Per pool: two pools in one
    namespace can leave out different metrics, and each count asks about its
    own. Without `pool`, the per-namespace name a run before 2026-12-22 used."""
    stem = f"series-count.{namespace}" if qualified else "series-count"
    return folder / FOLDER / (f"{stem}.{pool}.json" if pool else f"{stem}.json")


def _count_matches(p: Path, unit: rawdata.Unit) -> Optional[dict[str, Any]]:
    """The saved count file `p`, when it asked about this unit's names."""
    if not p.is_file():
        return None
    doc = json.loads(p.read_text(encoding="utf-8"))
    if (doc.get("question") or {}).get("query") != rawdata.count_query(unit.metrics or {},
                                                                       unit.namespace):
        return None
    return doc


def _count_path(folder: Path, unit: rawdata.Unit) -> Path:
    """The pool's own count file; the old per-namespace one when only it is
    there and it asked about these names (a day fetched before 2026-12-22)."""
    mine = count_file(folder, unit.namespace, unit.qualified, unit.pool)
    old = count_file(folder, unit.namespace, unit.qualified)
    if not mine.is_file() and _count_matches(old, unit) is not None:
        return old
    return mine


def _replies(path: Path) -> dict[str, Reply]:
    return {r.question.key(): r for r in record._read_replies(path)}


def _cluster_sha(ws: Path) -> str:
    return _sha((ws / "cluster.yaml").read_bytes())


# --------------------------------------------------------------------------- #
# 1. What a day left out
# --------------------------------------------------------------------------- #


def dry_run_builder(detectors: Path = lists.DEFAULT_DETECTORS) -> Builder:
    """The daily run's own build (lists._build, the real dry runs), for one
    pool. With `base_cluster`, its facts are today's, copied beside it."""

    def build(day: date, ws: Path, base_cluster: Optional[Path], pool: str) -> list[Question]:
        try:
            b = lists._build(day, detectors, ws, base_cluster=base_cluster, pool_ids=[pool])
        except Exception as exc:  # noqa: BLE001 - the day is skipped and says why
            raise LeftOutSkip(f"its list could not be built "
                              f"({'with the day' if base_cluster else 'with today'}'s "
                              f"cluster.yaml): {type(exc).__name__}: {exc}") from exc
        if pool in b.unlisted:
            raise LeftOutSkip(f"pool {pool} is not listed "
                              f"({'with the day' if base_cluster else 'with today'}'s "
                              f"cluster.yaml): {b.unlisted[pool]}")
        return [q for q in b.questions if q.pool == pool]

    return build


def day_unavailable(folder: Path, pool: str) -> dict[str, str]:
    """$VAR -> why it was not available for the pool that day: snapshot.json
    (pools[].variables.unavailable), else variables.json's "(not available:
    ...)" values."""
    from ascender.snapshot import manifest
    doc = manifest.read(folder)
    if doc is not None:
        for p in doc.get("pools") or []:
            if p.get("pool_id") == pool and isinstance(p.get("variables"), dict):
                return dict(p["variables"].get("unavailable") or {})
    vpath = folder / "variables.json"
    if not vpath.is_file():
        return {}
    listed = record.listed_pools(folder.parent.parent, folder.name) or []
    out: dict[str, str] = {}
    for key, value in json.loads(vpath.read_text(encoding="utf-8")).items():
        parts = str(key).split(".")
        if not (str(value).startswith("(not available: ") and parts[-1].startswith("$")):
            continue
        mine = parts[1] == pool if len(parts) == 3 else listed == [pool]
        if mine:
            why = str(value)[len("(not available: "):]
            out.setdefault(parts[-1], why[:-1] if why.endswith(")") else why)
    return out


def _values_now(ws: Path, folder: Path, pool: str) -> dict[str, str]:
    """The pool's variables today, from today's cluster.yaml and the day's
    saved traffic replies (what snapshot.json would say today)."""
    try:
        from ascender.snapshot import manifest
        from detectors.core import scope, timing
        cluster = scope.load_cluster(ws / "cluster.yaml")
        doc = manifest.pool_variables(cluster, folder, timing.moment_for_day(folder.name))
        return dict((doc.get(pool) or {}).get("variables") or {})
    except Exception:  # noqa: BLE001 - only the words "why" depend on it
        return {}


def _stands_alone(value: str, text: str) -> bool:
    """`value` is in `text` on its own: not inside a longer word or number
    (a pod count of 2 is not in `[2h]` or `0.25`)."""
    return re.search(r"(?<![\w.])" + re.escape(value) + r"(?![\w.])", text) is not None


def _why(q: Question, gone: Mapping[str, str], now: Mapping[str, str]) -> str:
    direct = [v for v in sorted(gone) if now.get(v) and _stands_alone(str(now[v]), q.query)]
    if direct:
        return "; ".join(f"{v} was not available that day ({gone[v]})" for v in direct)
    words = "the day's own cluster.yaml does not ask it"
    if gone:
        words += f" (that day, not available: {', '.join(sorted(gone))})"
    return words


def find(ws: Path, day: date, pool: str, *, build: Optional[Builder] = None) -> dict[str, Any]:
    """What one recorded day's list left out for one pool. Offline; reads
    only. {"day", "pool", "namespace", "status": "left_out" | "nothing" |
    "skipped", "how" (why skipped), "questions": [{"question", "why"}],
    "metrics": {name: {"label", "why"}}, "unavailable": {$VAR: why},
    "asked_differently": n (today's texts whose metrics the day asked in its
    own words), "not_cluster_yaml": n (not in the day's list, but its own
    cluster.yaml asks them today too: a rule or tool changed since; not
    fetched)}."""
    from ascender.recorder import daily
    ws = Path(ws).expanduser().resolve()   # the dry runs run in other folders
    build = build or dry_run_builder()
    pools = {str(p.get("id")): p for p in record.load_cluster(ws).get("pools") or []}
    if pool not in pools:
        raise LeftOutRefused(f"pool {pool!r} is not declared in cluster.yaml")
    ns = str(pools[pool]["namespace"])
    d = day.isoformat()
    folder = ws / "snapshots" / d
    row: dict[str, Any] = {"day": d, "pool": pool, "namespace": ns, "questions": [],
                           "metrics": {}, "unavailable": {}, "asked_differently": 0,
                           "not_cluster_yaml": 0}

    def skip(why: str) -> dict[str, Any]:
        return dict(row, status="skipped", how=why)

    if not (folder / "questions.jsonl").is_file():
        return skip("the day is not recorded yet; the daily run records it")
    listed = record.listed_pools(ws, d)
    if listed is None:
        return skip("the day has no question list of its own (not built, or another day's "
                    "reused); the daily run builds it")
    if pool not in listed:
        return skip("the day was not recorded for this pool; `ascender record backfill` "
                    "fetches a pool added later (R23)")
    if not daily.day_complete(ws, day, [pool]):
        return skip("the day is not complete for this pool yet; that is the daily run's")
    then_yaml = folder / "config-used" / "cluster" / "cluster.yaml"
    if not then_yaml.is_file():
        return skip("the day kept no cluster.yaml of its own (config-used/cluster/), so what "
                    "cluster.yaml changed can't be told")
    try:
        mine_now = build(day, ws, None, pool)
        with tempfile.TemporaryDirectory(prefix="ascender-left-out-") as t:
            then = Path(t) / "cluster.yaml"
            then.write_bytes(then_yaml.read_bytes())
            from detectors.core import facts
            facts.copy_facts(ws, Path(t))       # today's facts, so only cluster.yaml differs
            mine_then = build(day, ws, then, pool)
    except LeftOutSkip as exc:
        return skip(str(exc))

    day_list = record.read_questions(folder / "questions.jsonl")
    day_texts = {lists.normalize(q.query) for q in day_list}
    day_reads = _reads(q for q in day_list if q.pool == pool)
    new = _reads(mine_now) - _reads(mine_then)
    left = [q for q in mine_now if metric_names(q.query) & new
            and lists.normalize(q.query) not in day_texts]
    rest = [q for q in mine_now if q not in left and lists.normalize(q.query) not in day_texts]
    # Read differently today, but the day asked the same metrics in its own words.
    row["asked_differently"] = sum(1 for q in rest if metric_names(q.query) <= day_reads)
    # Not in the day's list, and not cluster.yaml's doing: the day's own
    # cluster.yaml asks it today too (a rule or tool changed since the day).
    row["not_cluster_yaml"] = len(rest) - row["asked_differently"]
    gone = day_unavailable(folder, pool)
    now = _values_now(ws, folder, pool) if left else {}
    row["unavailable"] = gone
    row["questions"] = [{"question": q, "why": _why(q, gone, now)} for q in left]
    held = _held_names(folder, ns) or set()
    for name, label in rawdata.detector_metrics(left).items():
        if name in new and name not in held:
            whys = sorted({x["why"] for x in row["questions"]
                           if name in metric_names(x["question"].query)})
            row["metrics"][name] = {"label": label, "why": "; ".join(whys)}
    row["status"] = "left_out" if (row["questions"] or row["metrics"]) else "nothing"
    return row


# --------------------------------------------------------------------------- #
# 2. The preview
# --------------------------------------------------------------------------- #


def _unit(found: Mapping[str, Any], folder: Path) -> rawdata.Unit:
    ns = found["namespace"]
    return rawdata.Unit(namespace=ns, pool=found["pool"], pools=(found["pool"],),
                        metrics={n: m["label"] for n, m in sorted(found["metrics"].items())},
                        metrics_from="the metrics the day's list left out",
                        qualified=_qualified(folder, ns))


def _saved_count(folder: Path, unit: rawdata.Unit) -> Optional[dict[str, int]]:
    """The saved left-out series count, when it asked about these names."""
    doc = _count_matches(_count_path(folder, unit), unit)
    if doc is None:
        return None
    return rawdata.series_counts(doc.get("body")) if doc.get("ok") else None


def _guess_chunks(ws: Path, day: date, unit: rawdata.Unit, bpr: float) -> tuple[int, str]:
    """Chunks for the left-out metrics before their count is saved: as on
    the newest other day whose own series count for the namespace holds
    them, else one chunk per metric (said so)."""
    names = set(unit.metrics or {})
    for snap in sorted((ws / "snapshots").glob("20*-*-*"), reverse=True):
        if snap.name == day.isoformat():
            continue
        counts = rawdata.saved_counts(snap, unit.namespace)
        if counts and names <= set(counts) | (_held_names(snap, unit.namespace) or set()):
            plan = rawdata.export_plan(day, {n: counts.get(n, 0) for n in names},
                                       unit.metrics or {}, unit.namespace, bpr,
                                       pool=unit.pool, qualified=unit.qualified)
            return len(plan), f"chunks as on {snap.name}"
    return len(names), f"a guess, one chunk for each of {len(names)} metrics"


def plan(ws: Path, pool_ids: list[str], days: list[date], *,
         build: Optional[Builder] = None) -> list[dict[str, Any]]:
    """One row per (day, pool), days oldest first: `find`'s row with
    "status" ("nothing", "skipped", "not_held", "held": all fetched already,
    "to_fetch": exact, "to_count": the raw count not saved yet, so the
    chunks are a guess), "requests", "how", "ask" (the questions without
    an ok reply yet). Sends nothing."""
    from ascender.snapshot import manifest
    ws = Path(ws).expanduser().resolve()   # the dry runs run in other folders
    build = build or dry_run_builder()
    held_from = rawdata._held_from(ws)
    bpr = rawdata.bytes_per_reading(ws)
    rows = []
    for day in days:
        folder = ws / "snapshots" / day.isoformat()
        for pid in pool_ids:
            row = find(ws, day, pid, build=build)
            row.update(requests=0, ask=[])
            if row["status"] != "left_out":
                row.setdefault("how", "the day's list left nothing out for this pool")
                rows.append(row)
                continue
            if held_from is None or day < held_from:
                row.update(status="not_held",
                           how=("no retention probe found data" if held_from is None else
                                f"Prometheus holds days from {held_from} on (newest probe)"))
                rows.append(row)
                continue
            if manifest.read(folder) is None:
                row.update(status="skipped", how="the day has no snapshot.json yet, so its "
                                                 "files can't be checked first")
                rows.append(row)
                continue
            moved = manifest.verify(folder)
            if moved:
                row.update(status="skipped",
                           how=f"the day's files no longer match snapshot.json ({moved[0]}"
                               + (f" and {len(moved) - 1} more" if len(moved) > 1 else "")
                               + "); a back-fill would hide that. `ascender snapshot check "
                                 f"--day {day}` shows it")
                rows.append(row)
                continue
            got = _replies(folder / FOLDER / REPLIES)
            row["ask"] = [x["question"] for x in row["questions"]
                          if not (got.get(x["question"].key()) and got[x["question"].key()].ok)]
            hows = [f"{len(row['ask'])} of {len(row['questions'])} question(s) to ask"]
            raw = 0
            exact = True
            if row["metrics"]:
                unit = _unit(row, folder)
                counts = _saved_count(folder, unit)
                if counts is None:
                    n, how = _guess_chunks(ws, day, unit, bpr)
                    raw, exact = 1 + n, False
                    hows.append(f"1 series count + about {n} raw chunk(s) ({how})")
                else:
                    done = rawdata._read_export_log(folder / "export.jsonl")
                    p = rawdata.export_plan(day, counts, unit.metrics or {}, unit.namespace,
                                            bpr, pool=unit.pool, qualified=unit.qualified)
                    raw = rawdata._left(p, done)
                    hows.append(f"{raw} of {len(p)} raw chunk(s) left")
            row["requests"] = len(row["ask"]) + raw
            row["status"] = ("held" if row["requests"] == 0 else
                             "to_fetch" if exact else "to_count")
            row["how"] = "; ".join(hows)
            rows.append(row)
    return rows


def preview_lines(rows: list[dict[str, Any]], *, show: bool = False) -> list[str]:
    out = []
    for r in rows:
        out.append(f"  {r['day']} {r['pool']}: {r['requests']} requests, {r['status']} "
                   f"({r.get('how')})")
        if r["status"] in ("nothing", "skipped"):
            continue
        by_why: dict[str, list[str]] = {}
        for x in r["questions"]:
            by_why.setdefault(x["why"], []).append(f"{x['question'].tool} {x['question'].label}")
        for why, labels in by_why.items():
            out.append(f"      {len(labels)} question(s) left out: {why}")
            if show:
                out += [f"        - {lab}" for lab in labels]
        if r["metrics"]:
            out.append(f"      raw metrics left out: {', '.join(sorted(r['metrics']))}")
        if r.get("asked_differently"):
            out.append(f"      {r['asked_differently']} other question(s) read differently "
                       "today; the day asked the same metrics in its own words, so they are "
                       "not asked again")
        if r.get("not_cluster_yaml"):
            out.append(f"      {r['not_cluster_yaml']} question(s) the day did not ask, but "
                       "its own cluster.yaml asks them today too (a rule or tool changed "
                       "since the day): not cluster.yaml's doing, not fetched")
    return out


# --------------------------------------------------------------------------- #
# 2. Fetching, with the owner's go
# --------------------------------------------------------------------------- #


def _person(who: Optional[str]) -> str:
    name = str(who or "").strip()
    if not name or name.startswith("<") or "\n" in name:
        raise LeftOutRefused(f"{WHAT}: say who gives the go (--who), the owner's name")
    if name.lower() in NOT_THE_OWNER:
        raise LeftOutRefused(f"{WHAT}: `{name}` is not a person. Only the owner gives this go; "
                             "it is never given under the standing rule")
    return name


def _write_replies(path: Path, replies: Mapping[str, Reply]) -> None:
    record._write_jsonl(path, list(replies.values()))


def _ask(capped: rawdata._Capped, qs: list[Question], folder: Path, budget: list[int], *,
         pause_s: float, sleep: Callable[[float], None], out: Callable[[str], None],
         stats: Optional[dict[str, int]] = None) -> dict[str, int]:
    """Ask each question once, in order; newest reply wins. The slow-down
    rules are the export's: a slow request or a token turned down stops the
    run (StopExport); the namespace's error budget spent stops it (StopUnit).
    `stats`: filled in as it goes, so the counts survive a stop."""
    path, errs = folder / FOLDER / REPLIES, folder / FOLDER / ERRORS
    got = _replies(path)
    errors = record._read_replies(errs)
    if stats is None:
        stats = {"asked": 0, "ok": 0, "failed": 0}
    try:
        for q in qs:
            if capped.sent:
                sleep(pause_s)
            r = capped.ask(q)
            stats["asked"] += 1
            got[q.key()] = r
            if r.ok:
                stats["ok"] += 1
            else:
                stats["failed"] += 1
                budget[0] -= 1
                errors.append(r)
                out(f"  failed: {q.tool} {q.label}: {r.error}")
            _write_replies(path, got)
            if errors:
                record._write_jsonl(errs, errors)
            if not r.ok and r.http_status in rawdata.AUTH_FAILED:
                raise rawdata.StopExport(f"the server turned the token down (HTTP "
                                         f"{r.http_status})")
            if not r.ok and budget[0] <= 0:
                raise rawdata.StopUnit(f"{rawdata.MAX_ERRORS} failed requests; last: {r.error}")
            if (r.elapsed_s or 0) > rawdata.SLOW_REQUEST_S:
                raise rawdata.StopExport(f"a request took {r.elapsed_s}s (limit "
                                         f"{rawdata.SLOW_REQUEST_S}s)")
    finally:
        if stats["asked"]:
            _write_replies(path, got)
    return stats


def _record(folder: Path) -> dict[str, Any]:
    p = folder / FOLDER / RECORD
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"schema": SCHEMA, "day": folder.name, "decided": DECIDED, "runs": []}


def fetch(ws: Path, rows: list[dict[str, Any]], *, who: str, client=None,
          pause_s: float = record.DEFAULT_PAUSE_S, out: Callable[[str], None] = print,
          sleep: Callable[[float], None] = time.sleep, max_requests: Optional[int] = None,
          environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Fetch what `plan`'s rows say is left (to_fetch, to_count), oldest
    first. The owner's go: refused unattended and for anyone but a person,
    before anything is read or sent. Returns {"sent", "stopped", "rows"}."""
    import gzip

    from ascender import ledger, unattended
    from ascender.snapshot import manifest
    unattended.refuse_if_set(WHAT, environ)
    who = _person(who)
    ws = Path(ws).expanduser().resolve()   # the dry runs run in other folders
    for p in record.load_cluster(ws).get("pools") or []:
        rawdata._POOL_IDS.setdefault(str(p["namespace"]), str(p["id"]))
    cluster_sha = _cluster_sha(ws)
    cluster_id = str(record.load_cluster(ws).get("cluster_id") or "")
    parallel = pace.workspace_parallel(ws)      # the raw chunks only; the questions one at a time
    own = client is None
    base = client or record.client_from_workspace(ws)
    capped = rawdata._Capped(base, max_requests)
    budget: dict[str, list[int]] = {}
    res: dict[str, Any] = {"sent": 0, "stopped": None, "rows": []}
    try:
        for row in rows:
            row = dict(row)
            res["rows"].append(row)
            if row["status"] not in ("to_fetch", "to_count"):
                row["result"] = {"held": "already fetched", "not_held": "missing: not held",
                                 "nothing": "nothing left out", "skipped": "skipped"
                                 }[row["status"]]
                out(f"{row['day']} {row['pool']}: {row['result']}")
                continue
            if res["stopped"] is not None:
                row["result"] = f"not asked: the run stopped ({res['stopped']})"
                out(f"{row['day']} {row['pool']}: {row['result']}")
                continue
            folder = ws / "snapshots" / row["day"]
            moved = manifest.verify(folder)
            if moved:                       # checked again right before the first write
                row["result"] = f"skipped: the day's files no longer match snapshot.json ({moved[0]})"
                out(f"{row['day']} {row['pool']}: {row['result']}")
                continue
            before = dict((manifest.read(folder) or {}).get("files") or {})
            left = budget.setdefault(row["namespace"], [rawdata.MAX_ERRORS])
            sent0 = capped.sent
            q_stats: dict[str, int] = {"asked": 0, "ok": 0, "failed": 0}
            x_stats: dict[str, Any] = {"asked": 0, "ok": 0, "failed": 0, "skipped": 0,
                                       "bytes": 0}
            stopped_here: Optional[str] = None
            try:
                # _ask pauses before each of its requests; the raw part's
                # series count gets its pause here.
                _ask(capped, list(row["ask"]), folder, left, pause_s=pause_s,
                     sleep=sleep, out=out, stats=q_stats)
                if row["metrics"]:
                    if capped.sent:
                        sleep(pause_s)
                    unit = _unit(row, folder)
                    rawdata._export_unit(unit, date.fromisoformat(row["day"]), folder,
                                         folder / "export.jsonl", capped, x_stats, left,
                                         pause_s=pause_s, out=out, sleep=sleep, gzip=gzip,
                                         several=True,
                                         count_file=_count_path(folder, unit),
                                         count_label=COUNT_LABEL, parallel=parallel)
            except rawdata.StopUnit as exc:
                stopped_here = f"stopped for this pool: {exc}"
            except rawdata.StopExport as exc:
                res["stopped"] = str(exc)
                stopped_here = f"stopped: {exc}"
            sent = capped.sent - sent0
            row.update(sent=sent, ok=q_stats["ok"] + x_stats["ok"],
                       failed=q_stats["failed"] + x_stats["failed"])
            row["result"] = stopped_here or (
                f"asked {q_stats['asked']} question(s) ({q_stats['failed']} failed), "
                f"fetched {x_stats['ok']} raw chunk(s) ({x_stats['failed']} failed)")
            out(f"{row['day']} {row['pool']}: {row['result']}")
            if sent:
                _write_record(ws, folder, row, who=who, cluster_sha=cluster_sha, before=before)
                rawdata._refresh_day_files(ws, date.fromisoformat(row["day"]))
                ev = ledger.make(
                    "day-left-out-fetched", who=who, source="chat", cluster_id=cluster_id,
                    pool_id=row["pool"], snapshot_id=row["day"],
                    detail={"day": row["day"], "pool": row["pool"],
                            "namespace": row["namespace"], "cluster_sha256": cluster_sha,
                            "questions": [x["question"].label for x in row["questions"]],
                            "metrics": sorted(row["metrics"]), "requests_sent": sent,
                            "ok": row["ok"], "failed": row["failed"],
                            "stopped": stopped_here,
                            "record": f"snapshots/{row['day']}/{FOLDER}/{RECORD}",
                            "decided": DECIDED})
                ledger.append(ledger.workspace_events(ws), [ev])
                row["event"] = ev["event_id"]
    finally:
        if own:
            base.close()
        res["sent"] = capped.sent
    return res


def _write_record(ws: Path, folder: Path, row: Mapping[str, Any], *, who: str,
                  cluster_sha: str, before: Mapping[str, str]) -> None:
    """Add this run to left-out/record.json: what was added and why, and
    each file it added or changed with its sha256 (the record itself, and
    the two fingerprint files renewed after it, aside)."""
    from ascender.snapshot import manifest
    rec_rel = f"{FOLDER}/{RECORD}"
    now = {k: v for k, v in manifest.fingerprints(folder).items()
           if k not in (rec_rel, "manifest.json")}
    was = {k: v for k, v in before.items() if k not in (rec_rel, "manifest.json")}
    got = _replies(folder / FOLDER / REPLIES)
    doc = _record(folder)
    doc["runs"].append({
        "at": ledger_now(), "who": who, "source": "chat",
        "pool": row["pool"], "namespace": row["namespace"], "cluster_sha256": cluster_sha,
        "unavailable_that_day": row.get("unavailable") or {},
        "questions": [{"key": x["question"].key(), "tool": x["question"].tool,
                       "label": x["question"].label, "why": x["why"],
                       "ok": (got[x["question"].key()].ok if x["question"].key() in got
                              else None)}
                      for x in row["questions"]],
        "metrics": {n: dict(m) for n, m in sorted(row["metrics"].items())},
        "requests_sent": row.get("sent", 0), "result": row.get("result"),
        "fingerprints_before": _files_digest(before),
        "added": {k: v for k, v in sorted(now.items()) if k not in was},
        "changed": {k: {"before": was[k], "after": v} for k, v in sorted(now.items())
                    if k in was and was[k] != v},
        "renewed": ["manifest.json", manifest.FILE],
    })
    record.atomic_write(folder / FOLDER / RECORD, json.dumps(doc, indent=1, sort_keys=True) + "\n")


def ledger_now() -> str:
    from ascender import ledger
    return ledger.now_text()


# --------------------------------------------------------------------------- #
# 3. The check (`ascender snapshot check`)
# --------------------------------------------------------------------------- #


def check(folder: Path) -> tuple[list[str], list[str]]:
    """(notes, problems) for a day's left-out record. Notes: each run, in
    plain words. Problems: a file a run added or changed that no longer has
    the sha256 the newest run recorded for it. No record: ([], [])."""
    from ascender.snapshot import manifest
    folder = Path(folder)
    p = folder / FOLDER / RECORD
    if not p.is_file():
        return [], []
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as exc:
        return [], [f"left-out: {FOLDER}/{RECORD} can't be read ({exc})"]
    notes, want = [], {}
    for run in doc.get("runs") or []:
        notes.append(f"left out, fetched later: {run.get('at')} by {run.get('who')} for pool "
                     f"{run.get('pool')}: {len(run.get('questions') or [])} question(s), "
                     f"{len(run.get('metrics') or {})} raw metric(s), "
                     f"{run.get('requests_sent')} request(s), cluster.yaml "
                     f"{str(run.get('cluster_sha256'))[:12]} ({FOLDER}/{RECORD})")
        want.update(run.get("added") or {})
        want.update({k: v["after"] for k, v in (run.get("changed") or {}).items()})
    now = manifest.fingerprints(folder)
    problems = []
    for rel, sha in sorted(want.items()):
        if rel == "export.jsonl":
            if rel not in now:
                problems.append(f"left-out: {rel} is gone")
            continue                # later exports may add lines; snapshot.json covers it
        if now.get(rel) != sha:
            problems.append(f"left-out: {rel} " + ("is gone" if rel not in now else
                                                   "no longer matches its back-fill record"))
    return notes, problems


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cmd(args: argparse.Namespace) -> int:
    from ascender import unattended
    ws = Path(os.path.expanduser(args.workspace)).resolve()
    first, last = args.from_day, args.to_day or args.from_day
    if last < first:
        print("refusing: --to is before --from")
        return 2
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    newest_full = datetime.now(timezone.utc).date() - timedelta(days=1)
    if last > newest_full:
        print(f"refusing: {last} is not over yet (newest full day is {newest_full})")
        return 2
    if args.confirm:
        # The owner's go is checked before the lists are built or anything is sent.
        try:
            unattended.refuse_if_set(WHAT)
            _person(args.who)
        except unattended.Refused as exc:
            print(f"REFUSED: {exc}")
            return 2
        except LeftOutRefused as exc:
            print(f"refusing: {exc}")
            return 2
    try:
        rows = plan(ws, list(args.pool), days)
    except LeftOutRefused as exc:
        print(f"refusing: {exc}")
        return 2
    total = sum(r["requests"] for r in rows)
    print(f"Data the recorded days left out, {first}..{last}, pool(s) {', '.join(args.pool)}, "
          f"with today's cluster.yaml (sha256 {_cluster_sha(ws)[:12]}):")
    print("\n".join(preview_lines(rows, show=args.show)))
    for d in days:
        n = sum(r["requests"] for r in rows if r["day"] == d.isoformat())
        print(f"  {d}: {n} requests")
    exact = all(r["status"] != "to_count" for r in rows)
    print(f"Total: {'' if exact else 'about '}{total} GET requests"
          + ("" if exact else " (the questions and series counts are exact; the raw chunks "
                              "are a guess until each count is saved)") + ".")
    if not args.confirm:
        print("These are new reads on past days: the owner's go (A6). Re-run with --confirm "
              "--who <the owner's name>.")
        return record._refuse(total, ws, args.pause, pace.workspace_parallel(ws))
    if total == 0:
        print("Nothing to send.")
        return 0
    cap = args.max_requests if args.max_requests is not None else total
    try:
        res = fetch(ws, rows, who=args.who, pause_s=args.pause, max_requests=cap)
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    print(f"Sent {res['sent']} GET requests (cap {cap}).")
    if res.get("stopped"):
        print(f"STOPPED: {res['stopped']}. What was saved stays saved; rerun to continue.")
        return 1
    return 1 if any(r.get("failed") for r in res["rows"]) else 0


def register(sub: "argparse._SubParsersAction") -> None:
    p = sub.add_parser("left-out", help="what recorded days left out because cluster.yaml was "
                                        "wrong then; fetch it with the owner's go (A6)")
    p.add_argument("--pool", action="append", required=True,
                   help="a declared pool the days were recorded for (repeat for several)")
    p.add_argument("--from", dest="from_day", required=True, type=record._parse_day)
    p.add_argument("--to", dest="to_day", type=record._parse_day, default=None)
    p.add_argument("--who", default=None,
                   help="the owner's name (needed with --confirm: the owner's go)")
    p.add_argument("--max-requests", type=cli_args.at_least(0), default=None,
                   help="never send more than this (default: the preview's count)")
    p.add_argument("--show", action="store_true", help="list each left-out question")
    record._common(p)
    p.set_defaults(func=_cmd)
