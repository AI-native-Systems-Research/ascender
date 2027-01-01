"""Phase 0b, step one: measure what a raw data export would cost.

Before any raw data is exported, `ascender record measure` sends four small
requests for one data day and turns the replies into real numbers:

1. A series count: how many series each detector metric has, in the pool's
   namespace, at the day's moment. One request.
2. Three trial chunks: one metric each from the vLLM servers, the EPP and the
   GPU exporter, over one hour. Each gives readings per series per hour,
   bytes per reading, and how long the server took. Three requests.

From those it estimates readings, bytes and requests per day for all
metrics, and the size of the back-fill. Nothing else is read. The export
itself is a later step and needs its own go.

Files: `<workspace>/snapshots/_measure/<capture-date>/`
    questions.jsonl, replies.jsonl   the count reply in full; trial replies
                                     without their bodies (sizes kept)
    series/trial-<family>.json       trial bodies (raw data; not in git)
    measure.json                     the numbers and estimates
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Union

from ascender import progress
from ascender.recorder import pace, record, summed
from ascender.recorder.model import Question, Reply, to_json
from detectors.core import files
from detectors.core import replies as core_replies
from detectors.core import cli_args

# One metric per source, picked because each has one series per server or
# GPU (no histogram buckets), so the trial stays small.
TRIAL_METRICS = {
    "vllm": "vllm:num_requests_running",
    "epp": "llm_d_epp_request_total",
    "gpu": "DCGM_FI_DEV_GPU_UTIL",
}
TRIAL_WINDOW = "1h"
# Largest reply we want any one export request to return.
MAX_REPLY_BYTES = 5_000_000
# Window lengths an export chunk may use, in hours (they divide a day).
CHUNK_HOURS = (24, 12, 8, 6, 4, 3, 2, 1)

_SELECTOR = re.compile(r'([a-zA-Z_:][a-zA-Z0-9_:]*)\s*\{([^}]*)\}')
_NOT_METRICS = {"by", "without", "on", "ignoring", "group_left", "group_right"}


def family(metric: str) -> str:
    if metric.startswith("vllm:"):
        return "vllm"
    if metric.startswith("llm_d_epp_"):
        return "epp"
    if metric.startswith("DCGM_"):
        return "gpu"
    return "other"


def detector_metrics(questions: list[Question]) -> dict[str, str]:
    """Metric name -> the label that scopes it to a namespace.

    Read from the detectors' own questions, so the export covers exactly
    what they use. GPU metrics carry the pod's namespace as
    `exported_namespace`; everything else uses `namespace`.
    """
    out: dict[str, str] = {}
    for q in questions:
        if q.tool == "extra":
            continue  # the extras span every namespace on purpose
        for m in _SELECTOR.finditer(q.query):
            name, matchers = m.group(1), m.group(2)
            if name in _NOT_METRICS:
                continue
            label = "exported_namespace" if "exported_namespace" in matchers else "namespace"
            out.setdefault(name, label)
    return dict(sorted(out.items()))


def _names_regex(names: list[str]) -> str:
    return "^(" + "|".join(re.escape(n).replace("\\:", ":") for n in names) + ")$"


def count_query(metrics: dict[str, str], namespace: str) -> str:
    """One query: series per metric name, grouped by its scoping label.

    The name is copied into a plain `metric` label first. `or` matches series
    on their labels with the metric name ignored, so grouping by `__name__`
    alone would make every series after the first part look like a duplicate
    and drop it.
    """
    parts = []
    for label in sorted(set(metrics.values())):
        names = [n for n, lab in metrics.items() if lab == label]
        sel = f'{{__name__=~"{_names_regex(names)}", {label}="{namespace}"}}'
        parts.append(f'count by (metric) (label_replace({sel}, "metric", "$1", "__name__", "(.+)"))')
    return " or ".join(parts)


def measure_questions(day: date, metrics: dict[str, str], namespace: str) -> list[Question]:
    moment = record.moment_for(day.isoformat())
    qs = [Question(tool="extra", label="measure.series_count", kind="instant", time=moment,
                   query=count_query(metrics, namespace))]
    for fam, metric in TRIAL_METRICS.items():
        label = metrics.get(metric, "exported_namespace" if fam == "gpu" else "namespace")
        qs.append(Question(tool="extra", label=f"measure.trial.{fam}", kind="instant",
                           time=moment,
                           query=f'{metric}{{{label}="{namespace}"}}[{TRIAL_WINDOW}]'))
    return qs


# --------------------------------------------------------------------------- #
# Turning replies into numbers
# --------------------------------------------------------------------------- #

def series_counts(body: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for s in ((body or {}).get("data") or {}).get("result") or []:
        name = (s.get("metric") or {}).get("metric")
        n = core_replies.series_value(s) if name else None
        if n is not None:
            out[name] = out.get(name, 0) + int(n)
    return out


def trial_stats(body: Any, reply_bytes: int, elapsed_s: Optional[float],
                window_hours: float = 1.0) -> dict[str, Any]:
    result = ((body or {}).get("data") or {}).get("result") or []
    samples = sum(len(s.get("values") or []) for s in result)
    n = len(result)
    return {
        "series": n,
        "readings": samples,
        "reply_bytes": reply_bytes,
        "elapsed_s": elapsed_s,
        "readings_per_series_per_hour": (samples / n / window_hours) if n else None,
        "bytes_per_reading": (reply_bytes / samples) if samples else None,
    }


def chunk_hours_for(day_bytes: float) -> int:
    """Longest window (hours) whose reply stays under MAX_REPLY_BYTES."""
    for h in CHUNK_HOURS:
        if day_bytes * h / 24 <= MAX_REPLY_BYTES:
            return h
    return CHUNK_HOURS[-1]


def estimate(counts: dict[str, int], trials: dict[str, dict[str, Any]],
             metrics: dict[str, str], days_to_backfill: int) -> dict[str, Any]:
    measured = {f: t for f, t in trials.items() if t.get("readings_per_series_per_hour")}
    if not measured:
        return {"error": "no trial returned data; nothing to estimate from"}
    # A source with no trial uses the busiest measured one (the safer guess).
    worst = max(measured.values(), key=lambda t: t["readings_per_series_per_hour"])

    per_metric = {}
    tot_readings = tot_bytes = 0.0
    tot_requests = 0
    for name in metrics:
        series = counts.get(name, 0)
        t = measured.get(family(name), worst)
        readings = series * t["readings_per_series_per_hour"] * 24
        nbytes = readings * t["bytes_per_reading"]
        hours = chunk_hours_for(nbytes)
        requests = math.ceil(24 / hours) if series else 0
        per_metric[name] = {"series": series, "readings_per_day": round(readings),
                            "bytes_per_day": round(nbytes), "chunk_hours": hours,
                            "requests_per_day": requests,
                            "rate_from": family(name) if family(name) in measured else "worst"}
        tot_readings += readings
        tot_bytes += nbytes
        tot_requests += requests
    return {
        "per_day": {"readings": round(tot_readings), "bytes": round(tot_bytes),
                    "requests": tot_requests,
                    "largest_reply_bytes": max((m["bytes_per_day"] * m["chunk_hours"] / 24
                                                for m in per_metric.values()), default=0)},
        "backfill": {"days": days_to_backfill, "readings": round(tot_readings * days_to_backfill),
                     "bytes": round(tot_bytes * days_to_backfill),
                     "requests": tot_requests * days_to_backfill},
        "metrics_with_no_series": sorted(n for n, m in per_metric.items() if not m["series"]),
        "per_metric": per_metric,
    }


# --------------------------------------------------------------------------- #
# Running it
# --------------------------------------------------------------------------- #

def _pool_namespace(workspace: Path, pool_id: Optional[str] = None) -> str:
    """The namespace `measure` reads: the given pool's, else the only pool's."""
    pools = record.load_cluster(workspace).get("pools") or []
    if pool_id is not None:
        for p in pools:
            if str(p.get("id")) == pool_id:
                return str(p["namespace"])
        raise SystemExit(f"pool {pool_id!r} is not declared in cluster.yaml")
    if len(pools) != 1:
        raise SystemExit(f"cluster.yaml declares {len(pools)} pools; pass --pool to say "
                         "which one to measure")
    return str(pools[0]["namespace"])


def _source_questions(workspace: Path) -> list[Question]:
    """Detector questions from the newest recorded day."""
    snaps = sorted(p for p in (workspace / "snapshots").glob("20*-*-*")
                   if (p / "questions.jsonl").is_file())
    if not snaps:
        raise SystemExit("no snapshot with questions.jsonl; run `ascender record list` first")
    return record.read_questions(snaps[-1] / "questions.jsonl")


def backfill_days(workspace: Path, day: date) -> int:
    probe = record.latest_probe(workspace) or {}
    oldest = probe.get("oldest_day_fully_held")
    if not oldest:
        return 0
    return (day - date.fromisoformat(oldest)).days + 1


def run_measure(workspace: Path, day: date, *, client=None, pause_s: float = 0.5,
                pool_id: Optional[str] = None) -> dict[str, Any]:
    ns = _pool_namespace(workspace, pool_id)
    metrics = detector_metrics(_source_questions(workspace))
    qs = measure_questions(day, metrics, ns)
    capture = datetime.now(timezone.utc)
    out = workspace / "snapshots" / "_measure" / capture.date().isoformat()
    (out / "series").mkdir(parents=True, exist_ok=True)
    record.atomic_write(out / "questions.jsonl", "".join(to_json(q) + "\n" for q in qs))

    own = client is None
    client = client or record.client_from_workspace(workspace)
    replies: list[Reply] = []
    try:
        for i, q in enumerate(qs):
            if i:
                time.sleep(pause_s)
            replies.append(client.ask(q))
    finally:
        if own:
            client.close()

    counts: dict[str, int] = {}
    trials: dict[str, dict[str, Any]] = {}
    lines = []
    for q, r in zip(qs, replies):
        raw = json.dumps(r.body, sort_keys=True) if r.body is not None else ""
        if q.label == "measure.series_count":
            counts = series_counts(r.body) if r.ok else {}
            lines.append(to_json(r))
        else:
            fam = q.label.rsplit(".", 1)[1]
            if r.ok:
                record.atomic_write(out / "series" / f"trial-{fam}.json", raw + "\n")
                trials[fam] = trial_stats(r.body, len(raw.encode()), r.elapsed_s)
            else:
                trials[fam] = {"error": r.error, "elapsed_s": r.elapsed_s}
            slim = Reply(question=r.question, captured_at=r.captured_at, ok=r.ok,
                         http_status=r.http_status, body=None, error=r.error,
                         elapsed_s=r.elapsed_s)
            d = json.loads(to_json(slim))
            d["body_bytes"] = len(raw.encode())
            lines.append(json.dumps(d, sort_keys=True, separators=(",", ":")))
    record.atomic_write(out / "replies.jsonl", "".join(l + "\n" for l in lines))

    result = {
        "data_day": day.isoformat(),
        "captured_at": capture.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "namespace": ns,
        "metrics": len(metrics),
        "requests_sent": len(qs),
        "failed": [r.question.label for r in replies if not r.ok],
        "series_count": counts,
        "series_total": sum(counts.values()),
        "trials": trials,
        "max_reply_bytes_target": MAX_REPLY_BYTES,
        "estimate": estimate(counts, trials, metrics, backfill_days(workspace, day)),
    }
    record.atomic_write(out / "measure.json", json.dumps(result, indent=1, sort_keys=True) + "\n")
    return result


def summary_lines(m: dict[str, Any]) -> list[str]:
    mb = lambda b: f"{b / 1e6:,.0f} MB"
    e = m["estimate"]
    lines = [f"Measured data day {m['data_day']}: {m['requests_sent']} requests, "
             f"failed: {', '.join(m['failed']) or 'none'}.",
             f"Series: {m['series_total']:,} across {len(m['series_count'])} of {m['metrics']} metrics."]
    for fam, t in m["trials"].items():
        if "error" in t:
            lines.append(f"  trial {fam}: FAILED ({t['error']})")
        else:
            lines.append(f"  trial {fam}: {t['series']} series, {t['readings']:,} readings in "
                         f"{TRIAL_WINDOW}, {t['reply_bytes'] / 1e3:,.0f} KB, {t['elapsed_s']}s; "
                         f"{t['readings_per_series_per_hour']:.0f} readings/series/hour")
    if "error" in e:
        lines.append(f"Estimate: {e['error']}")
        return lines
    d, b = e["per_day"], e["backfill"]
    lines += [f"Per day: {d['readings']:,} readings, {mb(d['bytes'])}, {d['requests']} requests "
              f"(largest reply about {mb(d['largest_reply_bytes'])}).",
              f"Back-fill: {b['days']} days, {mb(b['bytes'])}, {b['requests']:,} requests."]
    if e["metrics_with_no_series"]:
        lines.append(f"No series today ({len(e['metrics_with_no_series'])}): "
                     + ", ".join(e["metrics_with_no_series"]))
    return lines


# --------------------------------------------------------------------------- #
# The export: raw data for one data day, at 30-second resolution
# --------------------------------------------------------------------------- #
#
# Decided Nov 20: export one reading per 30 seconds per series (the cluster
# scrapes every 5 s; the detectors use 5-minute or longer windows), back-fill
# from Nov 6 (7 days before the first recorded day), then daily.
#
# Each request is a range query for one metric over one chunk of the day,
# so Prometheus returns its own value at each 30 s step. Files per day:
#     series-count.json          the day's series count reply (in git)
#     export.jsonl               one line per chunk: ok, bytes, sha256, ... (in git)
#     series/<metric>/<HHMM>.json.gz   the raw reply (not in git)

STEP_S = 30
READINGS_PER_SERIES_PER_DAY = 24 * 3600 // STEP_S
EXPORT_MAX_REPLY_BYTES = 10_000_000
DEFAULT_BYTES_PER_READING = 30.0
# Slow-down rules. Any one of them stops the run; what is saved stays saved,
# and a rerun picks up where it stopped.
SLOW_REQUEST_S = 30.0
MAX_ERRORS = 3


class StopExport(RuntimeError):
    pass


def _day_start(day: date) -> datetime:
    """Where the day's 24 hours of raw data start: 00:00 UTC, or, while a
    "so far" capture records today (lists.moment_override), 24 hours before
    its moment, so the export ends at the moment."""
    from ascender.recorder import lists
    moment = lists.overridden(day)
    if moment is not None:
        end = datetime.strptime(moment, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return end - timedelta(hours=24) + timedelta(seconds=STEP_S)
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def bytes_per_reading(workspace: Path) -> float:
    """From the newest measurement; the busiest source, to be safe."""
    found = sorted((workspace / "snapshots" / "_measure").glob("*/measure.json"))
    if not found:
        return DEFAULT_BYTES_PER_READING
    trials = json.loads(found[-1].read_text(encoding="utf-8")).get("trials") or {}
    vals = [t["bytes_per_reading"] for t in trials.values() if t.get("bytes_per_reading")]
    return max(vals) if vals else DEFAULT_BYTES_PER_READING


def export_plan(day: date, counts: dict[str, int], metrics: dict[str, str], namespace: str,
                bpr: float, *, pool: Optional[str] = None, qualified: bool = False,
                query_for: Optional[Callable[[str, str, str], str]] = None
                ) -> list[Question]:
    """Range questions, one per metric per chunk, in a stable order.

    `qualified`: the day exports several namespaces, so each chunk's label
    and file name carry the namespace (see `Unit`). `query_for(name, label,
    namespace)`: the question's text (default: the raw series; the summed
    exports pass `summed.export_query`)."""
    qs = []
    t0 = _day_start(day)
    tail = f".{namespace}" if qualified else ""
    for name, label in metrics.items():
        series = counts.get(name, 0)
        if not series:
            continue
        day_bytes = series * READINGS_PER_SERIES_PER_DAY * bpr
        hours = 24
        for h in CHUNK_HOURS:
            hours = h
            if day_bytes * h / 24 <= EXPORT_MAX_REPLY_BYTES:
                break
        for i in range(24 // hours):
            start = t0 + timedelta(hours=i * hours)
            end = start + timedelta(hours=hours) - timedelta(seconds=STEP_S)
            qs.append(Question(tool="export", label=f"export.{name}.{start:%H%M}{tail}",
                               query=(query_for(name, label, namespace) if query_for else
                                      f'{name}{{{label}="{namespace}"}}'), kind="range",
                               start=_fmt(start), end=_fmt(end), step=f"{STEP_S}s",
                               pool=pool or _pool_id_for(namespace)))
    return qs


_POOL_IDS: dict[str, str] = {}


def _pool_id_for(namespace: str) -> str:
    return _POOL_IDS.get(namespace, "_cluster")


def _chunk_path(folder: Path, q: Question) -> Path:
    """series/<metric>/<HHMM>.json.gz, or <HHMM>.<namespace>.json.gz when the
    day exports several namespaces. Metric names, HHMM and namespaces hold
    no ".", so the label splits cleanly."""
    parts = q.label[len("export."):].split(".")
    name, hhmm = parts[0], parts[1]
    tail = f".{parts[2]}" if len(parts) > 2 else ""
    return folder / "series" / name.replace(":", "_") / f"{hhmm}{tail}.json.gz"


# A chunk the server refuses as too big ("response body too large"). The
# chunk length comes from the series count at the day's end, so a day whose
# series came and went (an EPP rollout) can be bigger than planned. Such a
# chunk is asked again in shorter windows, down to one hour. The failure
# stays in export.jsonl; it is how a rerun knows to ask for the pieces.

def too_large(status: Optional[int], error: Optional[str]) -> bool:
    return status == 413 or "too large" in (error or "").lower()


def _parse(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def chunk_pieces(q: Question) -> list[Question]:
    """The chunk in the next shorter window that divides it, or [] at one hour."""
    start = _parse(q.start)
    span = _parse(q.end) - start + timedelta(seconds=STEP_S)
    hours = round(span.total_seconds() / 3600)
    shorter = [h for h in CHUNK_HOURS if h < hours and hours % h == 0]
    if not shorter:
        return []
    h = shorter[0]
    parts = q.label[len("export."):].split(".")
    tail = "".join(f".{p}" for p in parts[2:])
    out = []
    for i in range(hours // h):
        s = start + timedelta(hours=i * h)
        e = s + timedelta(hours=h) - timedelta(seconds=STEP_S)
        out.append(Question(tool=q.tool, label=f"export.{parts[0]}.{s:%H%M}{tail}",
                            query=q.query, kind=q.kind, start=_fmt(s), end=_fmt(e),
                            step=q.step, pool=q.pool))
    return out


def chunk_leaves(q: Question, done: dict[str, dict[str, Any]]) -> list[Question]:
    """The chunks that stand for `q`: itself, or, when it was refused as too
    large, its pieces (and theirs, in turn)."""
    d = done.get(q.key())
    if d and not d.get("ok") and too_large(d.get("http_status"), d.get("error")):
        pieces = chunk_pieces(q)
        if pieces:
            return [leaf for p in pieces for leaf in chunk_leaves(p, done)]
    return [q]


def _left(plan: list[Question], done: dict[str, dict[str, Any]]) -> int:
    return sum(1 for q0 in plan for q in chunk_leaves(q0, done)
               if not (done.get(q.key()) or {}).get("ok"))


# --------------------------------------------------------------------------- #
# Several pools (gap 13, decision Q25)
# --------------------------------------------------------------------------- #
#
# Raw data is exported per namespace: the questions are scoped by namespace,
# and two pools that share one get the same series (they are told apart
# later, by their server label, when the data is read). One `Unit` per
# namespace the day is recorded for, in cluster.yaml order, owned by its
# first pool.
#
# With one namespace the files are today's: series-count.json and
# series/<metric>/<HHMM>.json.gz. With several, each carries its namespace:
# series-count.<namespace>.json and series/<metric>/<HHMM>.<namespace>.json.gz,
# with export labels export.<metric>.<HHMM>.<namespace>. Readers find every
# chunk with `*.json.gz` and keep a pool's series by their labels.
#
# One namespace's problem never stops another's: a failed series count, or
# its error budget spent, stops that namespace for the run and the rest go
# on. A slow request (the server is struggling) or a token the server turns
# down (HTTP 401/403) stops the whole run, since every namespace would hit it.


@dataclass(frozen=True)
class Unit:
    namespace: str
    pool: str                       # the first declared pool in the namespace
    pools: tuple[str, ...]          # every pool of the day in the namespace
    metrics: Optional[dict[str, str]]   # metric name -> scoping label (None: no list)
    metrics_from: str               # where the metric list came from
    qualified: bool                 # several namespaces that day
    #: metric name -> scoping label, exported summed (ascender.recorder.summed); None: none
    summed: Optional[dict[str, str]] = None
    #: the flow-control group's metrics (ascender.recorder.summed); None: not asked
    flow: Optional[dict[str, str]] = None
    #: whether the flow-control group is asked here and why ({"asked", "why"}); None:
    #: the group does not apply to the day
    flow_record: Optional[dict[str, Any]] = None


@dataclass(frozen=True)
class _Group:
    """One added group of exports: the Unit field with its metrics, its
    count file stem and count label, and its name in words."""
    attr: str
    stem: str
    label: str
    words: str


SUMMED_GROUP = _Group("summed", summed.COUNT_STEM, summed.COUNT_LABEL, "summed")
FLOW_GROUP = _Group("flow", summed.FLOW_COUNT_STEM, summed.FLOW_COUNT_LABEL, "flow-control")
GROUPS = (SUMMED_GROUP, FLOW_GROUP)
GROUP_BY_NAME = {"epp-histograms": SUMMED_GROUP, "flow-control": FLOW_GROUP}


def flow_decision(workspace: Path, day: date, namespace: str) -> dict[str, Any]:
    """{"asked": bool, "why": ...}: is the flow-control group asked for the
    namespace that day? The day's saved record first (a rerun keeps the
    first answer), else the newest stored EPP config (ascender.flow_control)."""
    path = workspace / "snapshots" / day.isoformat() / summed.FLOW_RECORD
    if path.is_file():
        try:
            saved = (json.loads(path.read_text(encoding="utf-8")).get("namespaces") or {})
        except ValueError:
            saved = {}
        if namespace in saved:
            return dict(saved[namespace])
    from ascender import flow_control
    st = flow_control.namespace_state(workspace, namespace, day.isoformat())
    if st["on"] is False:
        return {"asked": False, "why": f"flow control is off in every EPP config of the "
                                       f"namespace ({st['config_day']})"}
    if st["on"] is None:
        return {"asked": True, "why": f"{st['why']}; asked anyway (a name with no series costs "
                                      "only the count)"}
    return {"asked": True, "why": f"flow control is on in {', '.join(st['epps_on'])} "
                                  f"(config of {st['config_day']})"}


def save_flow_records(workspace: Path, day: date, units: list["Unit"]) -> None:
    """The day's flow-control.json: per namespace, asked or not and why."""
    rows = {u.namespace: u.flow_record for u in units if u.flow_record is not None}
    if not rows:
        return
    path = workspace / "snapshots" / day.isoformat() / summed.FLOW_RECORD
    doc: dict[str, Any] = {}
    if path.is_file():
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            doc = {}
    have = dict(doc.get("namespaces") or {})
    new = {ns: r for ns, r in rows.items() if ns not in have}
    if not new:
        return
    have.update(new)
    path.parent.mkdir(parents=True, exist_ok=True)
    record.atomic_write(path, json.dumps({"day": day.isoformat(), "group": "flow-control",
                                          "namespaces": dict(sorted(have.items()))},
                                         indent=1, sort_keys=True) + "\n")


def _flow_fields(workspace: Path, day: date, namespace: str,
                 metrics: Optional[dict[str, str]]) -> dict[str, Any]:
    """The Unit's flow fields for a day the flow-control group applies to."""
    if metrics is None or not summed.flow_applies(workspace, day):
        return {}
    rec = flow_decision(workspace, day, namespace)
    return {"flow": summed.flow_metrics_for(metrics) if rec["asked"] else None,
            "flow_record": rec}


class StopUnit(RuntimeError):
    """One namespace stops for this run; the others go on."""


def _metrics_for(questions: list[Question], pools: set[str], *, alone: bool) -> dict[str, str]:
    if alone:
        return detector_metrics(questions)
    return detector_metrics([q for q in questions if q.pool in pools or q.pool in (None, "",
                                                                                   record.CLUSTER)])


#: Where an onboarding pool's metric list comes from, in plain words.
ONBOARDING_METRICS = ("the rule library's metrics and their older names, and the "
                      "detectors' metrics (the pool is onboarding)")


def onboarding_metrics(questions: Optional[list[Question]]) -> dict[str, str]:
    """The metric list for a pool that has no fit yet (decision Q25, step 2):
    every metric the generic rule library's rules read, the older name the
    library records for each (an older EPP build may report only that), and
    the metrics the three detectors read (the newest list's, any pool), so
    the stored days can be used to fit the pool later. name -> scoping label."""
    from ascender.rules import library as lib_mod
    out = {name: ("exported_namespace" if comp == "gpu" else "namespace")
           for name, comp in lib_mod.recorded_metrics().items()}
    for name, label in detector_metrics(questions or []).items():
        out.setdefault(name, label)
    return dict(sorted(out.items()))


#: Added to every unit's `metrics_from`.
CHECK_METRICS = "plus the daily checks' inputs"


def check_metrics() -> dict[str, str]:
    """What the per-day checks read raw from a stored day (the stalls and the
    router checks), name -> scoping label, and vLLM's prompt and output size
    histograms, which the pool twin's traffic falls back to when the router
    has none (ascender/sim/traffic.py; the names are in the leaf module
    ascender/sim/metrics.py, so this does not import the twin's code).
    Every pool records these,
    onboarding or watched, so the checks never depend on another tool
    happening to ask for the same metric. A metric the summed or the
    flow-control group asks (ascender/recorder/summed.py) is left to that
    group: listed raw here, it would be asked raw instead (raw wins), with
    every caller's series."""
    from ascender import routers, stalls
    from ascender.sim import metrics as sim_metrics
    out = dict(stalls.RAW_INPUTS)
    for name, label in (*routers.RAW_INPUTS.items(), *sim_metrics.RAW_INPUTS.items()):
        out.setdefault(name, label)
    return {name: label for name, label in sorted(out.items())
            if name not in summed.METRICS and name not in summed.FLOW_METRICS}


def _with_checks(metrics: dict[str, str]) -> dict[str, str]:
    for name, label in check_metrics().items():
        metrics.setdefault(name, label)
    return dict(sorted(metrics.items()))


def export_units(workspace: Path, day: date) -> list[Unit]:
    """The namespaces a day's raw data covers, with each one's metric list.

    A watched pool's metrics are the ones the detectors' questions read for
    it (the newest recorded day's list, as before). An onboarding pool
    (ascender.pool_state) has no questions yet: it gets `onboarding_metrics`.
    Either way the per-day checks' own inputs (`check_metrics`) are added. A
    day whose series are already counted is not asked for them (`export_plan`
    skips a metric with no count)."""
    from ascender import pool_state
    pools = record.day_pools(workspace, day.isoformat())
    by_ns: dict[str, list[str]] = {}
    for p in pools:
        by_ns.setdefault(str(p["namespace"]), []).append(str(p["id"]))
    try:
        questions: Optional[list[Question]] = _source_questions(workspace)
        why = ""
    except SystemExit as exc:
        questions, why = None, str(exc)
    alone = len(by_ns) == 1
    units = []
    with_summed = summed.applies(workspace, day)
    for ns, ids in by_ns.items():
        new = [pid for pid in ids if not pool_state.pool_state(workspace, pid).watched]
        if new:
            metrics = onboarding_metrics(questions)
            if len(new) < len(ids) and questions is not None:
                for name, label in _metrics_for(questions, set(ids) - set(new),
                                                alone=alone).items():
                    metrics.setdefault(name, label)
            metrics = _with_checks(metrics)
            units.append(Unit(namespace=ns, pool=ids[0], pools=tuple(ids), metrics=metrics,
                              metrics_from=f"{ONBOARDING_METRICS}; {CHECK_METRICS}",
                              qualified=not alone,
                              summed=summed.metrics_for(metrics) if with_summed else None,
                              **_flow_fields(workspace, day, ns, metrics)))
            continue
        if questions is None:
            units.append(Unit(namespace=ns, pool=ids[0], pools=tuple(ids), metrics=None,
                              metrics_from=why, qualified=not alone))
            continue
        metrics = _with_checks(_metrics_for(questions, set(ids), alone=alone))
        units.append(Unit(namespace=ns, pool=ids[0], pools=tuple(ids), metrics=metrics,
                          metrics_from=f"the detectors' questions; {CHECK_METRICS}",
                          qualified=not alone,
                          summed=summed.metrics_for(metrics) if with_summed else None,
                          **_flow_fields(workspace, day, ns, metrics)))
    return units


def _metrics(unit: Unit) -> dict[str, str]:
    """The unit's metric list; stops, as before, when no day has a question list."""
    if unit.metrics is None:
        raise SystemExit(unit.metrics_from)
    return unit.metrics


def count_path(folder: Path, unit: Unit) -> Path:
    return folder / (f"series-count.{unit.namespace}.json" if unit.qualified
                     else "series-count.json")


_COUNT_FILE = re.compile(r"^series-count(?:\.([a-z0-9][a-z0-9.-]*))?\.json$")
_COUNT_NS = re.compile(r'(?:exported_)?namespace="([^"]+)"')


def count_files(folder: Path) -> dict[str, Path]:
    """namespace -> the day's saved series count for it. The plain
    series-count.json says its namespace in its question."""
    out: dict[str, Path] = {}
    for p in sorted(Path(folder).glob("series-count*.json")):
        m = _COUNT_FILE.match(p.name)
        if not m:
            continue
        ns = m.group(1)
        if ns is None:
            try:
                q = (json.loads(p.read_text(encoding="utf-8")).get("question") or {}).get("query")
            except ValueError:
                continue
            found = sorted(set(_COUNT_NS.findall(str(q or ""))))
            if len(found) != 1:
                continue
            ns = found[0]
        out.setdefault(ns, p)
    return out


def saved_counts(folder: Path, namespace: str) -> Optional[dict[str, int]]:
    """The day's series count for a namespace, or None (none saved, or it failed)."""
    p = count_files(folder).get(namespace)
    return None if p is None else read_count(p)


def read_count(path: Path) -> Optional[dict[str, int]]:
    """A saved series count, or None (not there, or it failed)."""
    if not path.is_file():
        return None
    saved = json.loads(path.read_text(encoding="utf-8"))
    return series_counts(saved.get("body")) if saved.get("ok") else None
def _read_export_log(path: Path) -> dict[str, dict[str, Any]]:
    done: dict[str, dict[str, Any]] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                done[d["key"]] = d  # newest line wins
    return done


def _sha256_bytes(b: bytes) -> str:
    import hashlib
    return hashlib.sha256(b).hexdigest()


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    files.atomic_write_bytes(path, data)


def day_counts(client, day: date, metrics: dict[str, str], namespace: str,
               folder: Path, path: Optional[Path] = None,
               pool: Optional[str] = None, *, query: Optional[str] = None,
               label: str = "series_count") -> dict[str, int]:
    """The day's series count. Asked once and saved; a rerun reuses it.
    `pool`: the namespace's pool, on a day that records several (one pool:
    the question is as before). `query`, `label`: another count (the summed
    exports' own); a count saved for another list of names is asked again,
    so a name added to that list is counted too."""
    path = path or folder / "series-count.json"
    if path.is_file():
        saved = json.loads(path.read_text(encoding="utf-8"))
        same = query is None or (saved.get("question") or {}).get("query") == query
        if saved.get("ok") and same:
            return series_counts(saved.get("body"))
    q = Question(tool="extra", label=label, kind="instant",
                 time=record.moment_for(day.isoformat()),
                 query=query or count_query(metrics, namespace),
                 **({"pool": pool} if pool else {}))
    r = client.ask(q)
    record.atomic_write(path, json.dumps(json.loads(to_json(r)), indent=1, sort_keys=True) + "\n")
    if not r.ok:
        raise StopExport(f"series count failed: {r.error}")
    return series_counts(r.body)


#: HTTP replies that mean the token is not accepted: every namespace would get them.
AUTH_FAILED = (401, 403)


def export_day(workspace: Path, day: date, *, client=None, pause_s: float = 0.5,
               out=print, sleep=time.sleep,
               budget: Union[list[int], dict[str, list[int]], None] = None,
               parallel: Optional[int] = None) -> dict[str, Any]:
    """Export one data day, every namespace it is recorded for. Safe to run
    twice. Raises StopExport on a slow-down rule.

    `parallel`: the most chunk requests open at once; None reads cluster.yaml's
    prometheus.max_parallel_requests (missing: 1).

    `budget`: errors left, per namespace ({namespace: [n]}, filled in as
    needed), or a one-item list shared by every namespace (older callers).
    With one namespace, a spent budget stops the run, as before. With
    several, it stops that namespace only.
    """
    import gzip
    for p in record.load_cluster(workspace).get("pools") or []:
        _POOL_IDS.setdefault(str(p["namespace"]), str(p["id"]))
    units = export_units(workspace, day)
    for unit in units:
        _metrics(unit)             # no recorded question list: stop before asking anything
    if parallel is None:
        parallel = pace.workspace_parallel(workspace)
    folder = workspace / "snapshots" / day.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    save_flow_records(workspace, day, units)
    if budget is None:
        budget = {}

    def left(ns: str) -> list[int]:
        if isinstance(budget, list):
            return budget
        return budget.setdefault(ns, [MAX_ERRORS])

    own = client is None
    client = client or record.client_from_workspace(workspace)
    log_path = folder / "export.jsonl"
    stats: dict[str, Any] = {"asked": 0, "ok": 0, "failed": 0, "skipped": 0, "bytes": 0}
    stopped: dict[str, str] = {}
    try:
        for n, unit in enumerate(units):
            if n:
                sleep(pause_s)          # pace the next namespace's first request too
            try:
                _export_unit(unit, day, folder, log_path, client, stats, left(unit.namespace),
                             pause_s=pause_s, out=out, sleep=sleep, gzip=gzip,
                             several=len(units) > 1, parallel=parallel)
            except StopUnit as exc:
                if len(units) == 1:
                    raise StopExport(str(exc)) from exc
                stopped[unit.namespace] = str(exc)
                out(f"  {unit.namespace} (pool {', '.join(unit.pools)}): stopped for this run: "
                    f"{exc}. The other pools go on; a rerun picks it up.")
    finally:
        if own:
            client.close()
        _write_day_manifest(workspace, day)
        out(f"  fetched {stats['ok']} ok, {stats['failed']} failed, "
            f"{stats['bytes'] / 1e6:,.0f} MB downloaded.")
    if stopped:
        stats["stopped"] = stopped
    return stats


def _summed_count(client, day: date, unit: Unit, folder: Path,
                  g: _Group = SUMMED_GROUP) -> dict[str, int]:
    ms = getattr(unit, g.attr) or {}
    return day_counts(client, day, ms, unit.namespace, folder,
                      summed.count_path(folder, unit.namespace, unit.qualified, g.stem),
                      pool=unit.pool if unit.qualified else None,
                      query=summed.count_query(ms, unit.namespace),
                      label=g.label)


def _summed_plan(day: date, counts: dict[str, int], unit: Unit, bpr: float,
                 g: _Group = SUMMED_GROUP) -> list[Question]:
    return export_plan(day, counts, getattr(unit, g.attr) or {}, unit.namespace, bpr,
                       pool=unit.pool, qualified=unit.qualified, query_for=summed.export_query)


def _count_failed(exc: StopExport, stats: dict[str, Any]) -> None:
    """A series count the server answered with an error is a failed request
    for the row, so the run does not read as a success. A request cap
    reached sent nothing, so it is not counted."""
    if str(exc).startswith("series count failed"):
        stats["failed"] += 1


def _export_unit(unit: Unit, day: date, folder: Path, log_path: Path, client, stats, budget,
                 *, pause_s, out, sleep, gzip, several: bool, raw: bool = True,
                 count_file: Optional[Path] = None, count_label: str = "series_count",
                 groups: tuple = GROUPS, parallel: int = 1) -> None:
    """Export one namespace's part of the day. `raw=False`: its added
    groups only (`groups`: the summed back-fill gives one). `count_file`,
    `count_label`: the series count is saved there instead, and asked again
    when it asked about another list of names (the left-out back-fill,
    ascender.recorder.leftout). `parallel`: the most chunk requests open at
    once (cut to the hard limit, ascender.recorder.pace); the series counts
    are always asked first, one at a time, before any chunk."""
    bpr = bytes_per_reading(folder.parent.parent)
    plan: list[Question] = []
    try:
        if raw:
            counts = day_counts(client, day, _metrics(unit), unit.namespace, folder,
                                count_file or count_path(folder, unit),
                                pool=unit.pool if unit.qualified else None,
                                query=(count_query(_metrics(unit), unit.namespace)
                                       if count_file else None),
                                label=count_label)
            plan = export_plan(day, counts, _metrics(unit), unit.namespace, bpr,
                               pool=unit.pool, qualified=unit.qualified)
    except StopExport as exc:
        _count_failed(exc, stats)
        raise StopUnit(str(exc)) from exc
    asked_before = raw
    for g in groups:
        if not getattr(unit, g.attr):
            continue
        if asked_before:
            sleep(pause_s)
        asked_before = True
        try:
            plan += _summed_plan(day, _summed_count(client, day, unit, folder, g), unit, bpr, g)
        except StopExport as exc:
            if not raw:
                _count_failed(exc, stats)
                raise StopUnit(str(exc)) from exc
            # The raw data goes on: the detectors need it. The day stays
            # incomplete (no count for the group), so the next run asks again.
            out(f"  {unit.namespace}: the {g.words} count failed ({exc}); the raw data goes on "
                f"and the {g.words} part waits for the next run.")
    done = _read_export_log(log_path)
    todo = []
    skipped = 0
    for q in (leaf for q0 in plan for leaf in chunk_leaves(q0, done)):
        d = done.get(q.key())
        p = _chunk_path(folder, q)
        if d and d.get("ok") and p.is_file() and _sha256_bytes(p.read_bytes()) == d["sha256"]:
            skipped += 1
        else:
            todo.append(q)
    stats["skipped"] += skipped
    where = f" {unit.namespace} (pool {', '.join(unit.pools)})" if several else ""
    out(f"Exporting {day}{where}: {len(plan)} chunks, {len(todo)} to fetch, "
        f"{skipped} already saved.")
    progress.expect(len(todo))
    with log_path.open("a", encoding="utf-8") as log:
        def take(q: Question, r: Any) -> Optional[Exception]:
            """Save one reply and log it. Returns the stop a slow-down rule
            calls for (it is raised once nothing is open), or None."""
            stats["asked"] += 1
            line: dict[str, Any] = {"key": q.key(), "label": q.label, "start": q.start,
                                    "end": q.end, "step": q.step, "pool": q.pool,
                                    "captured_at": r.captured_at, "ok": r.ok,
                                    "http_status": r.http_status, "elapsed_s": r.elapsed_s,
                                    "error": r.error}
            if r.ok:
                body = json.dumps(r.body, sort_keys=True, separators=(",", ":")).encode()
                gz = gzip.compress(body, mtime=0)
                _write_bytes_atomic(_chunk_path(folder, q), gz)
                result = (r.body.get("data") or {}).get("result") or []
                line.update(bytes=len(body), stored_bytes=len(gz), sha256=_sha256_bytes(gz),
                            series=len(result),
                            readings=sum(len(s.get("values") or []) for s in result))
                stats["ok"] += 1
                stats["bytes"] += len(body)
            pieces = [] if r.ok or not too_large(r.http_status, r.error) else chunk_pieces(q)
            if not r.ok and pieces:
                # Not an error to count: the pieces are asked next instead.
                stats["split"] = stats.get("split", 0) + 1
                todo[:0] = pieces
                progress.expect(len(pieces))
                out(f"  {q.label}: the server said too large; asking again as "
                    f"{len(pieces)} shorter pieces.")
            elif not r.ok:
                stats["failed"] += 1
                budget[0] -= 1
            log.write(json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n")
            log.flush()
            if not r.ok and several and r.http_status in AUTH_FAILED:
                return StopExport(f"the server turned the token down (HTTP {r.http_status}); "
                                  "every pool would get the same")
            if not r.ok and budget[0] <= 0:
                return StopUnit(f"{MAX_ERRORS} failed requests; last: {r.error}")
            if (r.elapsed_s or 0) > SLOW_REQUEST_S:
                return StopExport(f"a request took {r.elapsed_s}s (limit {SLOW_REQUEST_S}s)")
            return None

        limit = pace.open_limit(parallel)
        if limit == 1:
            while todo:
                q = todo.pop(0)
                if stats["asked"]:
                    sleep(pause_s)
                stop = take(q, client.ask(q))
                if stop is not None:
                    raise stop
            return
        _fetch_parallel(todo, client, take, stats, limit=limit, pause_s=pause_s, sleep=sleep)


def _fetch_parallel(todo: list[Question], client, take: Callable[[Question, Any],
                                                                 Optional[Exception]],
                    stats: dict[str, Any], *, limit: int, pause_s: float,
                    sleep: Callable[[float], None]) -> None:
    """Ask `todo` with up to `limit` requests open at once (issue #425).

    The rules are the ones of the loop above, one at a time:
    - the pause holds between one request's start and the next;
    - every reply is saved and logged here, in this thread, as it comes;
    - a slow-down rule (a slow reply, a token turned down, the error budget
      spent) or a request cap reached stops the start of any new request.
      Before each start, every reply already in is taken first, so no
      request starts once a rule has said stop. The requests still open
      are waited for and saved, and then the first stop is raised.
    Only `client.ask` runs in the worker threads."""
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    limit = pace.open_limit(limit)
    open_: dict[Any, Question] = {}
    stop: Optional[BaseException] = None

    def settle(done) -> None:
        nonlocal stop
        for fut in sorted(done, key=lambda f: order[f]):
            q = open_.pop(fut)
            try:
                r = fut.result()
            except BaseException as exc:     # a request cap reached, a refused token file
                stop = stop or exc
                continue
            got = take(q, r)
            if stop is None and got is not None:
                stop = got

    order: dict[Any, int] = {}
    started = 0
    with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="prom") as pool:
        while open_ or (todo and stop is None):
            if todo and stop is None and len(open_) < limit:
                if stats["asked"] or started:
                    sleep(pause_s)
                settle([f for f in open_ if f.done()])
                if stop is not None:
                    continue
                q = todo.pop(0)
                fut = pool.submit(client.ask, q)
                order[fut] = started
                open_[fut] = q
                started += 1
                continue
            done, _ = wait(list(open_), return_when=FIRST_COMPLETED)
            settle(done)
    if stop is not None:
        raise stop


def _write_day_manifest(workspace: Path, day: date) -> None:
    """Refresh the day's manifest so it fingerprints the raw data too."""
    d = day.isoformat()
    folder = workspace / "snapshots" / d
    try:
        qs = record.day_questions(d, workspace)
        had_replies = True
    except FileNotFoundError:
        qs, had_replies = [], False
    m = record.build_manifest(d, workspace, qs)
    if not had_replies:
        m.not_collected.append({"what": "replies",
                                "why": "this day has raw data only; its replies were not recorded"})
    record.atomic_write(folder / "manifest.json",
                        json.dumps(json.loads(to_json(m)), indent=2, sort_keys=True) + "\n")


def saved_summed_count(folder: Path, namespace: str,
                       g: _Group = SUMMED_GROUP) -> Optional[dict[str, int]]:
    """A day's saved summed count for a namespace, or None. The plain
    series-count-summed.json says its namespace in its question."""
    for qualified in (True, False):
        p = summed.count_path(folder, namespace, qualified, g.stem)
        if not p.is_file():
            continue
        doc = json.loads(p.read_text(encoding="utf-8"))
        query = str((doc.get("question") or {}).get("query") or "")
        if not qualified and f'namespace="{namespace}"' not in query:
            continue
        return series_counts(doc.get("body")) if doc.get("ok") else None
    return None


def _current_summed_count(folder: Path, unit: Unit,
                          g: _Group = SUMMED_GROUP) -> Optional[dict[str, int]]:
    """The day's saved summed count, when it asked about the unit's list as
    it is now (else None: it is asked again)."""
    path = summed.count_path(folder, unit.namespace, unit.qualified, g.stem)
    if not path.is_file():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    if (doc.get("question") or {}).get("query") != summed.count_query(getattr(unit, g.attr) or {},
                                                                     unit.namespace):
        return None
    return series_counts(doc.get("body")) if doc.get("ok") else None


def _summed_part(workspace: Path, day: date, unit: Unit, folder: Path,
                 done: dict[str, dict[str, Any]], bpr: float,
                 g: _Group = SUMMED_GROUP) -> dict[str, Any]:
    """A namespace's summed exports for a day: {"left": chunks still needed,
    or None when the day has no summed count yet; "chunks", "how": the
    guess then}. The guess is the plan from the newest other day's saved
    summed count for the namespace, else one chunk per metric (said so)."""
    ms = getattr(unit, g.attr) or {}
    counts = _current_summed_count(folder, unit, g)
    if counts is not None:
        return {"left": _left(_summed_plan(day, counts, unit, bpr, g), done)}
    for snap in sorted((workspace / "snapshots").glob("20*-*-*"), reverse=True):
        other = saved_summed_count(snap, unit.namespace, g) if snap != folder else None
        if other is not None:
            nbytes = sum(other.get(m, 0) for m in ms) * READINGS_PER_SERIES_PER_DAY * bpr
            return {"left": None, "chunks": len(_summed_plan(day, other, unit, bpr, g)),
                    "bytes": nbytes, "how": f"{g.words}: as on {snap.name}"}
    n = len(ms)
    return {"left": None, "chunks": n, "bytes": 0.0,
            "how": f"{g.words}: a guess, one chunk for each of {n} metrics (no {g.words} count "
                   "saved yet)"}


def export_preview(workspace: Path, day: date) -> list[dict[str, Any]]:
    """Per namespace the day is recorded for: {"namespace", "pools", "left"}.
    "left": chunks still needed, or None when that namespace has no saved
    series count yet (then "estimate" gives chunks and bytes, see
    `estimate_unit`). Sends nothing."""
    folder = workspace / "snapshots" / day.isoformat()
    done = _read_export_log(folder / "export.jsonl")
    bpr = bytes_per_reading(workspace)
    out = []
    for unit in export_units(workspace, day):
        counts = read_count(count_path(folder, unit))
        row: dict[str, Any] = {"namespace": unit.namespace, "pools": list(unit.pools),
                               "metrics": None if unit.metrics is None else len(unit.metrics),
                               "metrics_from": unit.metrics_from, "left": None}
        if counts is None:
            row["estimate"] = estimate_unit(workspace, day, unit)
        else:
            plan = export_plan(day, counts, _metrics(unit), unit.namespace, bpr, pool=unit.pool,
                               qualified=unit.qualified)
            row["left"] = _left(plan, done)
        for g in GROUPS:
            if not getattr(unit, g.attr):
                continue
            part = _summed_part(workspace, day, unit, folder, done, bpr, g)
            if part["left"] is not None and row["left"] is not None:
                row["left"] += part["left"]
            else:
                est = row.get("estimate") or {"chunks": row["left"], "bytes": 0.0,
                                              "how": "raw: from the saved series count",
                                              "counts": 0}
                extra = part["left"] if part["left"] is not None else part["chunks"]
                row["estimate"] = {"chunks": est["chunks"] + extra,
                                   "bytes": est["bytes"] + part.get("bytes", 0.0),
                                   "how": est["how"] + ("; " + part["how"] if "how" in part
                                                        else ""),
                                   "counts": est.get("counts", 1)
                                   + (1 if part["left"] is None else 0)}
                row["left"] = None
        if unit.flow_record is not None:
            row["flow_control"] = dict(unit.flow_record)
        out.append(row)
    return out


def preview_export(workspace: Path, day: date) -> Optional[int]:
    """Chunks a day still needs, or None when a namespace of the day has no
    saved series count."""
    rows = export_preview(workspace, day)
    if any(r["left"] is None for r in rows):
        return None
    return sum(r["left"] for r in rows)


def _newest_measure(workspace: Path) -> Optional[dict[str, Any]]:
    found = sorted((workspace / "snapshots" / "_measure").glob("*/measure.json"))
    return json.loads(found[-1].read_text(encoding="utf-8")) if found else None


def estimate_unit(workspace: Path, day: date, unit: Unit) -> dict[str, Any]:
    """Chunks and bytes for one namespace that has no series count yet.

    From the newest measurement when it measured this namespace. Otherwise
    an upper guess, said as such: each metric with a measured count is
    scaled by this namespace's servers against the measured one's (from the
    newest saved cluster-wide reply), and each metric with no count is one
    chunk. A metric with no series costs nothing, so the real number is
    lower or the same."""
    m = _newest_measure(workspace)
    bpr = bytes_per_reading(workspace)
    if m is None:
        return {"chunks": 0, "bytes": 0.0, "how": "no measurement to estimate from"}
    metrics = _metrics(unit)
    if m.get("namespace") == unit.namespace or (not unit.qualified and m.get("namespace") is None):
        plan = export_plan(day, m["series_count"], metrics, unit.namespace, bpr,
                           pool=unit.pool, qualified=unit.qualified)
        nbytes = sum(m["series_count"].get(n, 0) for n in metrics) \
            * READINGS_PER_SERIES_PER_DAY * bpr
        return {"chunks": len(plan), "bytes": nbytes, "how": "from the newest measurement"}
    servers = servers_by_namespace(workspace)
    mine, theirs = servers.get(unit.namespace), servers.get(str(m.get("namespace")))
    scale = (mine / theirs) if mine and theirs else None
    counts: dict[str, int] = {}
    for name in metrics:
        n = m["series_count"].get(name)
        counts[name] = max(1, math.ceil(n * scale)) if (n and scale) else 1
    plan = export_plan(day, counts, metrics, unit.namespace, bpr, pool=unit.pool,
                       qualified=unit.qualified)
    nbytes = sum(counts.values()) * READINGS_PER_SERIES_PER_DAY * bpr
    how = (f"upper guess: {mine} server(s) here against {theirs} measured in "
           f"{m.get('namespace')}" if scale else
           "upper guess: one chunk per metric (no server count to scale by)")
    return {"chunks": len(plan), "bytes": nbytes, "how": how}


def servers_by_namespace(workspace: Path) -> dict[str, int]:
    """vLLM servers per namespace from the newest day's saved cluster-wide
    reply (vllm_servers.by_pool_label). Empty when there is none."""
    from detectors.core import traffic as core_traffic
    from detectors.core.replies import read_replies, vector_rows
    want = " ".join(core_traffic.SERVERS_BY_LABEL_QUERY.split())
    for snap in sorted((workspace / "snapshots").glob("20*-*-*"), reverse=True):
        path = snap / "replies" / "replies.jsonl"
        if not path.is_file():
            continue
        for r in read_replies(path):
            if " ".join(r.question.query.split()) == want and r.ok:
                out: dict[str, int] = {}
                for lab, v in vector_rows(r) or []:
                    if v is not None:
                        ns = lab.get("namespace") or ""
                        out[ns] = out.get(ns, 0) + int(v)
                return out
    return {}


def requests_left(workspace: Path, day: date) -> tuple[int, float, list[dict[str, Any]]]:
    """(export requests a run for the day still sends, bytes to download
    for the namespaces not counted yet, the per-namespace rows). A
    namespace with no saved series count costs its count request plus its
    estimate. Sends nothing."""
    rows = export_preview(workspace, day)
    total, nbytes = 0, 0.0
    for r in rows:
        if r["left"] is None:
            r["requests"] = r["estimate"]["chunks"] + r["estimate"].get("counts", 1)
            nbytes += r["estimate"]["bytes"]
        else:
            r["requests"] = r["left"]
        total += r["requests"]
    return total, nbytes, rows


def estimate_export(workspace: Path, day: date) -> tuple[int, float]:
    """Chunks and bytes for a day, from the newest measurement's counts."""
    chunks, nbytes = 0, 0.0
    for unit in export_units(workspace, day):
        e = estimate_unit(workspace, day, unit)
        chunks += e["chunks"]
        nbytes += e["bytes"]
    return chunks, nbytes


def export_days(workspace: Path, days: list[date], *, pause_s: float = 0.5, out=print,
                parallel: Optional[int] = None) -> int:
    budget: dict[str, list[int]] = {}        # errors left, per namespace, for the whole run
    client = record.client_from_workspace(workspace)
    try:
        for d in days:  # oldest first
            export_day(workspace, d, client=client, pause_s=pause_s, out=out, budget=budget,
                       parallel=parallel)
    except StopExport as exc:
        out(f"STOPPED: {exc}. What was saved stays saved; rerun to continue.")
        return 1
    finally:
        client.close()
    return 0


# --------------------------------------------------------------------------- #
# Back-fill for a pool added later (decision R23)
# --------------------------------------------------------------------------- #
#
# `ascender record backfill --pool P [--pool Q ...] --from D --to D [--confirm]`
#
# Raw data only, for days recorded before the pool was declared. Each pool's
# namespace gets its own files, beside what the day already holds:
# series-count.<namespace>.json and series/<metric>/<HHMM>.<namespace>.json.gz,
# with lines added to export.jsonl. Nothing the day already holds changes, the
# day's question list and its replies are not touched, and the day does not
# become due again: the daily run still checks it for the pools it was listed
# with (record.listed_pools).
#
# Refused for a pool the day was already recorded for (its days are the daily
# run's), for a day not over yet, and without --confirm. A day Prometheus no
# longer holds (the newest retention probe) is "not held", never zero. Safe to
# run twice: what is saved is skipped. Through the recorder's GET-only
# client, with the usual pause and slow-down rules, one request at a time
# (the chunks up to prometheus.max_parallel_requests at once,
# ascender.recorder.pace), and it never sends more than --max-requests
# (default: the preview's count).

BACKFILL_LOG = "_backfill"


class BackfillRefused(ValueError):
    pass


def _backfill_unit(workspace: Path, day: date, pool_id: str,
                   questions: Optional[list[Question]]) -> tuple[Optional[Unit], Optional[str]]:
    """(the unit to back-fill, None) or (None, why not)."""
    from ascender import pool_state
    pools = {str(p["id"]): p for p in record.load_cluster(workspace).get("pools") or []}
    if pool_id not in pools:
        raise BackfillRefused(f"pool {pool_id!r} is not declared in cluster.yaml")
    ns = str(pools[pool_id]["namespace"])
    listed = record.listed_pools(workspace, day.isoformat())
    if listed is None:
        return None, ("the day has no question list of its own yet; the daily run records it "
                      "for every declared pool")
    if pool_id in listed:
        return None, "the day was recorded for this pool: it is the daily run's"
    if ns in {str(pools[x]["namespace"]) for x in listed if x in pools}:
        return None, f"the day already exports namespace {ns} (another pool's)"
    if pool_state.pool_state(workspace, pool_id).watched:
        if questions is None:
            return None, "no recorded question list to take the metrics from"
        metrics, how = _metrics_for(questions, {pool_id}, alone=False), "the detectors' questions"
    else:
        metrics, how = onboarding_metrics(questions), ONBOARDING_METRICS
    return Unit(namespace=ns, pool=pool_id, pools=(pool_id,), metrics=metrics,
                metrics_from=how, qualified=True,
                summed=summed.metrics_for(metrics) if summed.applies(workspace, day) else None,
                **_flow_fields(workspace, day, ns, metrics)), None


def _held_from(workspace: Path) -> Optional[date]:
    probe = record.latest_probe(workspace) or {}
    oldest = probe.get("oldest_day_fully_held")
    return date.fromisoformat(oldest) if oldest else None


def backfill_plan(workspace: Path, pool_ids: list[str], days: list[date]) -> list[dict[str, Any]]:
    """One row per (day, pool), days oldest first: {"day", "pool", "namespace",
    "status", "requests", "how"}. Sends nothing.

    status: "held" (saved already: 0 requests), "to_fetch" (its series count
    is saved; "requests" is exact), "to_count" (no count yet; "requests" is 1
    for the count plus an upper guess of chunks, see `estimate_unit`),
    "not_held" (Prometheus no longer holds the day), "skipped" (see "how")."""
    try:
        questions: Optional[list[Question]] = _source_questions(workspace)
    except SystemExit:
        questions = None
    held_from = _held_from(workspace)
    bpr = bytes_per_reading(workspace)
    rows = []
    for day in days:
        folder = workspace / "snapshots" / day.isoformat()
        done = _read_export_log(folder / "export.jsonl")
        for pid in pool_ids:
            row: dict[str, Any] = {"day": day.isoformat(), "pool": pid, "requests": 0}
            unit, why = _backfill_unit(workspace, day, pid, questions)
            if unit is None:
                row.update(status="skipped", how=why, namespace=None)
                rows.append(row)
                continue
            row["namespace"] = unit.namespace
            row["metrics"] = len(unit.metrics or {})
            if held_from is None or day < held_from:
                row.update(status="not_held",
                           how=("no retention probe found data" if held_from is None else
                                f"Prometheus holds days from {held_from} on (newest probe)"))
                rows.append(row)
                continue
            counts = read_count(count_path(folder, unit))
            if counts is None:
                e = estimate_unit(workspace, day, unit)
                row.update(status="to_count", requests=1 + e["chunks"],
                           how=f"1 series count + {e['chunks']} chunks ({e['how']})")
            else:
                plan = export_plan(day, counts, _metrics(unit), unit.namespace, bpr,
                                   pool=unit.pool, qualified=True)
                left = _left(plan, done)
                row.update(status="held" if left == 0 else "to_fetch", requests=left,
                           how=f"{len(plan)} chunks from the saved series count, {left} left")
            for g in GROUPS:
                if not getattr(unit, g.attr):
                    continue
                part = _summed_part(workspace, day, unit, folder, done, bpr, g)
                if part["left"] is None:
                    row["requests"] += 1 + part["chunks"]
                    row["how"] += (f"; 1 {g.words} count + {part['chunks']} chunks "
                                   f"({part['how']})")
                    if row["status"] == "held":
                        row["status"] = "to_fetch"
                else:
                    row["requests"] += part["left"]
                    row["how"] += f"; {g.words}: {part['left']} left"
                    if row["status"] == "held" and part["left"]:
                        row["status"] = "to_fetch"
            rows.append(row)
    return rows


class _Capped:
    """The recorder's client, counting every request and refusing past the
    cap. The count is taken under a lock, so requests sent in parallel never
    go past it either."""

    def __init__(self, client, cap: Optional[int]) -> None:
        import threading
        self.client, self.cap, self.sent = client, cap, 0
        self._lock = threading.Lock()

    def ask(self, q: Question) -> Any:
        with self._lock:
            if self.cap is not None and self.sent >= self.cap:
                raise StopExport(f"the request cap ({self.cap}) is reached")
            self.sent += 1
        return self.client.ask(q)


def _refresh_day_files(workspace: Path, day: date) -> None:
    """After a back-fill, the day's fingerprints: the recorder's manifest.json
    gets its file hashes renewed (nothing else in it changes, so the pools it
    was recorded for stay as they were), and snapshot.json too."""
    folder = workspace / "snapshots" / day.isoformat()
    path = folder / "manifest.json"
    if path.is_file():
        doc = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and "files" in doc:
            doc["files"] = record.hash_folder(folder)
            record.atomic_write(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")
    from ascender.snapshot import manifest as snap_manifest
    snap_manifest.refresh_files(folder)


def backfill(workspace: Path, pool_ids: list[str], days: list[date], *, client=None,
             pause_s: float = 0.5, out=print, sleep=time.sleep,
             max_requests: Optional[int] = None,
             parallel: Optional[int] = None) -> dict[str, Any]:
    """Back-fill the raw data. Returns {"sent", "rows": [...]}, each row the
    plan's with "result". Writes snapshots/_backfill/<first>..<last>.json.
    `parallel`: as for `export_day`."""
    import gzip
    if parallel is None:
        parallel = pace.workspace_parallel(workspace)
    try:
        questions: Optional[list[Question]] = _source_questions(workspace)
    except SystemExit:
        questions = None
    plan = {(r["day"], r["pool"]): r for r in backfill_plan(workspace, pool_ids, days)}
    own = client is None
    base = client or record.client_from_workspace(workspace)
    capped = _Capped(base, max_requests)
    budget: dict[str, list[int]] = {}
    stats_all: dict[str, Any] = {"sent": 0, "rows": []}
    stopped: Optional[str] = None
    try:
        for day in days:
            folder = workspace / "snapshots" / day.isoformat()
            touched = False
            for pid in pool_ids:
                row = dict(plan[(day.isoformat(), pid)])
                if stopped is not None:
                    row["result"] = f"not asked: the run stopped ({stopped})"
                elif row["status"] in ("to_count", "to_fetch"):
                    unit, _why = _backfill_unit(workspace, day, pid, questions)
                    if unit is not None:
                        save_flow_records(workspace, day, [unit])
                    stats: dict[str, Any] = {"asked": 0, "ok": 0, "failed": 0, "skipped": 0,
                                             "bytes": 0}
                    before = capped.sent
                    try:
                        if capped.sent:
                            sleep(pause_s)
                        _export_unit(unit, day, folder, folder / "export.jsonl", capped, stats,
                                     budget.setdefault(unit.namespace, [MAX_ERRORS]),
                                     pause_s=pause_s, out=out, sleep=sleep, gzip=gzip,
                                     several=True, parallel=parallel)
                        row["result"] = (f"fetched {stats['ok']} chunk(s), {stats['failed']} "
                                         f"failed, {stats['skipped']} already saved")
                    except StopUnit as exc:
                        row["result"] = f"stopped for this pool: {exc}"
                    except StopExport as exc:
                        stopped = str(exc)
                        row["result"] = f"stopped: {exc}"
                    row["sent"] = capped.sent - before
                    row["ok"], row["failed"] = stats["ok"], stats["failed"]
                    touched = True
                else:
                    row["result"] = {"held": "already saved", "not_held": "missing: not held",
                                     "skipped": "skipped"}[row["status"]]
                stats_all["rows"].append(row)
                out(f"{row['day']} {pid}: {row['result']}")
            if touched:
                _refresh_day_files(workspace, day)
    finally:
        if own:
            base.close()
        stats_all["sent"] = capped.sent
        stats_all["stopped"] = stopped
        if days:
            name = f"{days[0].isoformat()}..{days[-1].isoformat()}.json"
            files_log = workspace / "snapshots" / BACKFILL_LOG / name
            record.atomic_write(files_log, json.dumps(
                dict(stats_all, pools=pool_ids, captured_at=_fmt(datetime.now(timezone.utc))),
                indent=1, sort_keys=True) + "\n")
    return stats_all


def _cmd_backfill(args: argparse.Namespace) -> int:
    ws = Path(os.path.expanduser(args.workspace))
    first, last = args.from_day, args.to_day or args.from_day
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    newest_full = datetime.now(timezone.utc).date() - timedelta(days=1)
    if last > newest_full:
        print(f"refusing: {last} is not over yet (newest full day is {newest_full})")
        return 2
    try:
        rows = backfill_plan(ws, list(args.pool), days)
    except BackfillRefused as exc:
        print(f"refusing: {exc}")
        return 2
    total = sum(r["requests"] for r in rows)
    print(f"Back-fill raw data, {first}..{last}, pool(s) {', '.join(args.pool)}:")
    for r in rows:
        print(f"  {r['day']} {r['pool']}: {r['requests']} requests, {r['status']} ({r['how']})")
    by_pool: dict[str, int] = {}
    for r in rows:
        by_pool[r["pool"]] = by_pool.get(r["pool"], 0) + r["requests"]
    for pid, n in by_pool.items():
        print(f"  pool {pid}: {n} requests")
    exact = all(r["status"] != "to_count" for r in rows)
    print(f"Total: {'' if exact else 'at most '}{total} GET requests"
          + ("" if exact else " (the series counts are exact; the chunks are an upper guess "
                              "until each count is saved)") + ".")
    if not args.confirm:
        return record._refuse(total, ws, args.pause, pace.workspace_parallel(ws))
    cap = args.max_requests if args.max_requests is not None else total
    res = backfill(ws, list(args.pool), days, pause_s=args.pause, max_requests=cap)
    print(f"Sent {res['sent']} GET requests (cap {cap}).")
    if res.get("stopped"):
        print(f"STOPPED: {res['stopped']}. What was saved stays saved; rerun to continue.")
        return 1
    return 1 if any(r.get("failed") for r in res["rows"]) else 0


# --------------------------------------------------------------------------- #
# Summed back-fill (the owner's go, 2026-11-30)
# --------------------------------------------------------------------------- #
#
# `ascender record backfill-summed --from D --to D [--confirm]`
#
# The summed exports (ascender.recorder.summed) for days recorded before
# `summed_from`. Only for the namespaces whose raw data the day already
# holds, with the same file names that day uses for them (one namespace
# alone: no namespace in the name). Nothing the day holds changes, its
# question list and replies are not touched, and it does not become due:
# a day before `summed_from` is complete without them.
#
# Refused for a day on or after `summed_from` (the daily run's), for a day
# not over yet, and without --confirm. A day Prometheus no longer holds is
# "not held", never zero. Safe to run twice. Through the recorder's GET-only
# client, with the usual pause and slow-down rules, one request at a time
# (the chunks up to prometheus.max_parallel_requests at once), and never more
# than --max-requests (default: the preview's count).


def summed_backfill_units(workspace: Path, day: date, group: str = "epp-histograms"
                          ) -> tuple[list[Unit], Optional[str]]:
    """(the day's namespaces to add a group's exports to, None), or ([], why
    not). The flow-control group: a namespace whose EPPs have flow control
    off is a unit with no metrics, and its `flow_record` says why."""
    g = GROUP_BY_NAME[group]
    key = summed.GROUPS[group][0]
    folder = workspace / "snapshots" / day.isoformat()
    first = summed.start_day(workspace, key)
    if first is not None and day >= first:
        return [], f"the daily run records this day with them ({key}: {first})"
    held = count_files(folder) if folder.is_dir() else {}
    if not held:
        return [], "the day holds no raw data"
    pool_of: dict[str, str] = {}
    for p in record.load_cluster(workspace).get("pools") or []:
        pool_of.setdefault(str(p["namespace"]), str(p["id"]))
    units = []
    for ns, path in held.items():
        raw = read_count(path) or {}
        pid = pool_of.get(ns, record.CLUSTER)
        extra: dict[str, Any] = {}
        if g is SUMMED_GROUP:
            extra["summed"] = summed.metrics_for(raw)
        else:
            rec = flow_decision(workspace, day, ns)
            extra = {"flow": summed.flow_metrics_for(raw) if rec["asked"] else None,
                     "flow_record": rec}
        units.append(Unit(namespace=ns, pool=pid, pools=(pid,), metrics=None,
                          metrics_from=f"the {g.words} back-fill (raw data not asked)",
                          qualified=path.name != "series-count.json", **extra))
    return units, None


def summed_backfill_plan(workspace: Path, days: list[date], group: str = "epp-histograms"
                         ) -> list[dict[str, Any]]:
    """One row per (day, namespace), days oldest first: {"day", "namespace",
    "pool", "status", "requests", "how"}. status: "held", "to_fetch",
    "to_count", "not_held" or "skipped" (namespace None, or flow control
    off there; see "how"). Sends nothing."""
    g = GROUP_BY_NAME[group]
    held_from = _held_from(workspace)
    bpr = bytes_per_reading(workspace)
    rows = []
    for day in days:
        folder = workspace / "snapshots" / day.isoformat()
        units, why = summed_backfill_units(workspace, day, group)
        if not units:
            rows.append({"day": day.isoformat(), "namespace": None, "pool": None,
                         "status": "skipped", "requests": 0, "how": why})
            continue
        done = _read_export_log(folder / "export.jsonl")
        for unit in units:
            row: dict[str, Any] = {"day": day.isoformat(), "namespace": unit.namespace,
                                   "pool": unit.pool, "requests": 0}
            if not getattr(unit, g.attr):
                row.update(status="skipped",
                           how=(unit.flow_record or {}).get("why") or "nothing to ask")
            elif held_from is None or day < held_from:
                row.update(status="not_held",
                           how=("no retention probe found data" if held_from is None else
                                f"Prometheus holds days from {held_from} on (newest probe)"))
            else:
                part = _summed_part(workspace, day, unit, folder, done, bpr, g)
                if part["left"] is None:
                    row.update(status="to_count", requests=1 + part["chunks"],
                               how=f"1 {g.words} count + {part['chunks']} chunks ({part['how']})")
                else:
                    row.update(status="held" if part["left"] == 0 else "to_fetch",
                               requests=part["left"], how=f"{part['left']} chunks left")
            rows.append(row)
    return rows


def backfill_summed(workspace: Path, days: list[date], *, client=None, pause_s: float = 0.5,
                    out=print, sleep=time.sleep, max_requests: Optional[int] = None,
                    counts_only: bool = False, group: str = "epp-histograms",
                    parallel: Optional[int] = None) -> dict[str, Any]:
    """Run the summed back-fill for one group. Returns {"sent", "stopped",
    "rows"}. Writes snapshots/_backfill/<summed|flow-control>-<first>..<last>.json.
    `counts_only`: ask and save each day's count and nothing else, so the
    next preview is exact. `parallel`: as for `export_day`."""
    import gzip
    if parallel is None:
        parallel = pace.workspace_parallel(workspace)
    g = GROUP_BY_NAME[group]
    plan = {(r["day"], r["namespace"]): r for r in summed_backfill_plan(workspace, days, group)}
    own = client is None
    base = client or record.client_from_workspace(workspace)
    capped = _Capped(base, max_requests)
    budget: dict[str, list[int]] = {}
    res: dict[str, Any] = {"sent": 0, "rows": []}
    stopped: Optional[str] = None
    try:
        for day in days:
            folder = workspace / "snapshots" / day.isoformat()
            units, _why = summed_backfill_units(workspace, day, group)
            touched = False
            if units and g is FLOW_GROUP:
                save_flow_records(workspace, day, units)
            for unit in units or [None]:
                row = dict(plan[(day.isoformat(), unit.namespace if unit else None)])
                if unit is None or row["status"] not in ("to_count", "to_fetch"):
                    row["result"] = {"held": "already saved", "not_held": "missing: not held",
                                     "skipped": "skipped"}[row["status"]]
                elif stopped is not None:
                    row["result"] = f"not asked: the run stopped ({stopped})"
                else:
                    stats: dict[str, Any] = {"asked": 0, "ok": 0, "failed": 0, "skipped": 0,
                                             "bytes": 0}
                    before = capped.sent
                    try:
                        if capped.sent:
                            sleep(pause_s)
                        if counts_only:
                            if row["status"] == "to_count":
                                try:
                                    got = _summed_count(capped, day, unit, folder, g)
                                except StopExport as exc:
                                    if not str(exc).startswith("series count failed"):
                                        raise
                                    _count_failed(exc, stats)
                                    raise StopUnit(str(exc)) from exc
                                n = sum(got.values())
                                row["series"] = n
                                row["result"] = f"{g.words} count saved: {n} series"
                            else:
                                row["result"] = f"{g.words} count already saved"
                        else:
                            _export_unit(unit, day, folder, folder / "export.jsonl", capped,
                                         stats, budget.setdefault(unit.namespace, [MAX_ERRORS]),
                                         pause_s=pause_s, out=out, sleep=sleep, gzip=gzip,
                                         several=True, raw=False, groups=(g,),
                                         parallel=parallel)
                            row["result"] = (f"fetched {stats['ok']} chunk(s), "
                                             f"{stats['failed']} failed, {stats['skipped']} "
                                             "already saved")
                    except StopUnit as exc:
                        row["result"] = f"stopped for this namespace: {exc}"
                    except StopExport as exc:
                        stopped = str(exc)
                        row["result"] = f"stopped: {exc}"
                    row["sent"] = capped.sent - before
                    row["ok"], row["failed"] = stats["ok"], stats["failed"]
                    row["bytes"] = stats["bytes"]
                    touched = True
                res["rows"].append(row)
                out(f"{row['day']} {row['namespace'] or ''}: {row['result']}")
            if touched:
                _refresh_day_files(workspace, day)
    finally:
        if own:
            base.close()
        res["sent"], res["stopped"] = capped.sent, stopped
        if days:
            stem = "summed" if g is SUMMED_GROUP else "flow-control"
            name = f"{stem}-{days[0].isoformat()}..{days[-1].isoformat()}.json"
            record.atomic_write(workspace / "snapshots" / BACKFILL_LOG / name, json.dumps(
                dict(res, captured_at=_fmt(datetime.now(timezone.utc))),
                indent=1, sort_keys=True) + "\n")
    return res


def flow_series_per_day(workspace: Path, days: list[date]) -> dict[str, int]:
    """{day: flow-control series, every namespace}, from the saved counts."""
    out = {}
    for day in days:
        folder = workspace / "snapshots" / day.isoformat()
        n, seen = 0, False
        for ns in count_files(folder) if folder.is_dir() else {}:
            got = saved_summed_count(folder, ns, FLOW_GROUP)
            if got is not None:
                seen = True
                n += sum(got.values())
        if seen:
            out[day.isoformat()] = n
    return out


def flow_size_lines(workspace: Path, days: list[date]) -> list[str]:
    """Per day and namespace, the flow-control series the saved counts give."""
    lines = []
    for day in days:
        folder = workspace / "snapshots" / day.isoformat()
        per = {}
        for ns in sorted(count_files(folder) if folder.is_dir() else {}):
            got = saved_summed_count(folder, ns, FLOW_GROUP)
            if got is not None:
                per[ns] = sum(got.values())
        if per:
            total = sum(per.values())
            lines.append(f"  {day}: {total:,} flow-control series ("
                         + ", ".join(f"{ns} {n:,}" for ns, n in per.items()) + ")"
                         + (f"; over {summed.FLOW_SERIES_ASK:,}: ask the owner before the real run"
                            if total > summed.FLOW_SERIES_ASK else ""))
    return lines


def _cmd_backfill_summed(args: argparse.Namespace) -> int:
    ws = Path(os.path.expanduser(args.workspace))
    first, last = args.from_day, args.to_day or args.from_day
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    newest_full = datetime.now(timezone.utc).date() - timedelta(days=1)
    if last > newest_full:
        print(f"refusing: {last} is not over yet (newest full day is {newest_full})")
        return 2
    group = getattr(args, "group", None) or "epp-histograms"
    rows = summed_backfill_plan(ws, days, group)
    total = sum(r["requests"] for r in rows)
    if group == "flow-control":
        print(f"Back-fill the flow-control metrics ({', '.join(sorted(summed.FLOW_METRICS))}; "
              f"the ones with {summed.DROP_LABEL} summed over it), {first}..{last}:")
    else:
        print(f"Back-fill the summed exports ({', '.join(summed.FAMILIES)}, summed over "
              f"{summed.DROP_LABEL}), {first}..{last}:")
    for r in rows:
        print(f"  {r['day']} {r['namespace'] or '-'}: {r['requests']} requests, {r['status']} "
              f"({r['how']})")
    exact = all(r["status"] != "to_count" for r in rows)
    print(f"Total: {'' if exact else 'about '}{total} GET requests"
          + ("" if exact else " (a guess until each day's summed count is saved)") + ".")
    if not args.confirm:
        return record._refuse(total, ws, args.pause,
                              1 if args.counts_only else pace.workspace_parallel(ws))
    if args.counts_only:
        n = sum(1 for r in rows if r["status"] == "to_count")
        cap = args.max_requests if args.max_requests is not None else n
        res = backfill_summed(ws, days, pause_s=args.pause, max_requests=cap, counts_only=True,
                              group=group)
        if group == "flow-control":
            for line in flow_size_lines(ws, days):
                print(line)
    else:
        if not exact and args.max_requests is None:
            print("refusing: some days have no summed count yet, so the total is a guess. Run "
                  "with --counts-only first (one request per day and namespace), or give "
                  "--max-requests.")
            return 2
        if group == "flow-control":
            big = [d for d, n in flow_series_per_day(ws, days).items()
                   if n > summed.FLOW_SERIES_ASK]
            if big and not args.large_ok:
                print(f"refusing: {', '.join(big)} would add over {summed.FLOW_SERIES_ASK:,} "
                      "flow-control series a day (about twice the EPP histogram group). Ask the "
                      "owner; with their go, run again with --large-ok.")
                return 2
        cap = args.max_requests if args.max_requests is not None else total
        res = backfill_summed(ws, days, pause_s=args.pause, max_requests=cap, group=group)
    print(f"Sent {res['sent']} GET requests (cap {cap}).")
    if res.get("stopped"):
        print(f"STOPPED: {res['stopped']}. What was saved stays saved; rerun to continue.")
        return 1
    return 1 if any(r.get("failed") for r in res["rows"]) else 0


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _cmd_measure(args: argparse.Namespace) -> int:
    ws = Path(os.path.expanduser(args.workspace))
    day = args.day or (datetime.now(timezone.utc).date() - timedelta(days=1))
    if not args.confirm:
        print(f"Measure raw data cost for {day}: {1 + len(TRIAL_METRICS)} small requests "
              f"(1 series count, {len(TRIAL_METRICS)} one-hour trial chunks).")
        return record._refuse(1 + len(TRIAL_METRICS), ws, args.pause)
    m = run_measure(ws, day, pause_s=args.pause, pool_id=args.pool)
    print("\n".join(summary_lines(m)))
    return 1 if m["failed"] else 0


def _cmd_export(args: argparse.Namespace) -> int:
    ws = Path(os.path.expanduser(args.workspace))
    first, last = args.from_day, args.to_day or args.from_day
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    newest_full = datetime.now(timezone.utc).date() - timedelta(days=1)
    if last > newest_full:
        print(f"refusing: {last} is not over yet (newest full day is {newest_full})")
        return 2
    if not args.confirm:
        total = 0
        nbytes = 0.0
        for d in days:
            n, b, _rows = requests_left(ws, d)
            total += n
            nbytes += b
        print(f"Export {first}..{last} ({len(days)} days) at {STEP_S}s steps: about {total} "
              f"requests, about {nbytes / 1e6:,.0f} MB to download.")
        return record._refuse(total, ws, args.pause, pace.workspace_parallel(ws))
    return export_days(ws, days, pause_s=args.pause)


def register(sub: "argparse._SubParsersAction") -> None:
    p = sub.add_parser("measure", help="measure raw data export cost (4 small requests)")
    p.add_argument("--day", type=record._parse_day, default=None,
                   help="data day, YYYY-MM-DD (default: yesterday, UTC)")
    p.add_argument("--pool", default=None,
                   help="the pool whose namespace to measure (needed when several are declared)")
    record._common(p)
    p.set_defaults(func=_cmd_measure)

    p = sub.add_parser("backfill", help="raw data for a pool added later, on days recorded "
                                        "before it was declared (R23)")
    p.add_argument("--pool", action="append", required=True,
                   help="a declared pool (repeat for several)")
    p.add_argument("--from", dest="from_day", required=True, type=record._parse_day)
    p.add_argument("--to", dest="to_day", type=record._parse_day, default=None)
    p.add_argument("--max-requests", type=cli_args.at_least(0), default=None,
                   help="never send more than this (default: the preview's count)")
    record._common(p)
    p.set_defaults(func=_cmd_backfill)

    p = sub.add_parser("backfill-summed", help="the summed EPP per-request histograms for days "
                                               "recorded before summed_from")
    p.add_argument("--from", dest="from_day", required=True, type=record._parse_day)
    p.add_argument("--to", dest="to_day", type=record._parse_day, default=None)
    p.add_argument("--max-requests", type=cli_args.at_least(0), default=None,
                   help="never send more than this (default: the preview's count, which must "
                        "be exact: run --counts-only first)")
    p.add_argument("--counts-only", action="store_true",
                   help="ask and save each day's summed count only, so the preview is exact")
    p.add_argument("--group", choices=sorted(GROUP_BY_NAME), default="epp-histograms",
                   help="which group: the EPP per-request histograms (summed_from, the "
                        "default) or the flow-control metrics (flow_control_from)")
    p.add_argument("--large-ok", action="store_true",
                   help="flow-control group: go on above the size that needs the owner's go")
    record._common(p)
    p.set_defaults(func=_cmd_backfill_summed)

    p = sub.add_parser("export", help="export raw data for one day or a range, oldest first")
    p.add_argument("--from", dest="from_day", required=True, type=record._parse_day)
    p.add_argument("--to", dest="to_day", type=record._parse_day, default=None)
    record._common(p)
    p.set_defaults(func=_cmd_export)
