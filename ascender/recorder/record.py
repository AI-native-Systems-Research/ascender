"""Phase 0a recorder, second half: ask each saved question once and save the reply.

    ascender record probe              [--workspace W] [--confirm]
    ascender record day  --day D       [--workspace W] [--confirm]
    ascender record days --from D --to D [--workspace W] [--confirm]

Without `--confirm` nothing is sent and the token is not read: each command
only prints how many requests it would send, then exits with code 2.

It does not run the detectors and touches no tool state. Every request goes
through `ascender.recorder.prom.PromClient` (GET only, one host, three paths).
See ascender/recorder/model.py for the folder layout and record format.

Extra files this module writes in a snapshot folder:

    questions-extra.jsonl   the extra questions (and buildinfo) it added
    replies/errors.jsonl    every failed reply ever seen, so a later retry
                            that succeeds never hides an earlier failure
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from ascender.recorder.model import (
    CLUSTER, Manifest, Question, Reply, question_from_dict, to_json,
)
from ascender import progress
from ascender.recorder import pace, prom
from ascender.recorder.prom import PromClient, PromSettings, buildinfo_question
from detectors.core import files

#: No default path: the workspace is found by ascender.recorder.cli
#: (--workspace, else $ASCENDER_WORKSPACE, else the current folder when it
#: is a workspace). No default names a cluster.
DEFAULT_WORKSPACE = None
DEFAULT_PAUSE_S = pace.DEFAULT_PAUSE_S
CHECKPOINT_EVERY = 10

#: How many finished days back the probe reports on: whether each one's
#: 7-day lookback is fully held. Days roll with the capture date, because a
#: fixed list would be one workspace's history (callers may pass their own).
PROBE_TARGET_DAYS_BACK = 5
#: The days whose end (moment_for, 23:59:59Z) the probe always checks, in
#: days before the capture date: yesterday and the day before (so a new or
#: rarely used pool shows data at once), the start of yesterday's 7-day
#: lookback (8), and a few deeper ones for how far back a first snapshot
#: can start. The target days' lookback starts are added to these.
PROBE_DAYS_BACK = (1, 2, 8, 15, 22, 29)
#: How far back the server-label check looks for vLLM series.
SERVER_LABEL_WINDOW = "7d"
#: How far back a detector run looks.
LOOKBACK = timedelta(days=7)

# --------------------------------------------------------------------------- #
# All PromQL this module sends, in one place.
#
# Every extra question covers ALL namespaces on purpose (gap 13): it must see
# the other llm-d namespaces and any pool nobody declared. They are asked as instant
# queries at the day's moment, so `[1d]` is the 24 hours ending at the moment.
# --------------------------------------------------------------------------- #

EXTRA_QUERIES: tuple[tuple[str, str], ...] = (
    # 1a. Shared traffic check, the shared metric (decision A12): requests each
    #     EPP handled over the day.
    ("traffic_check.request_total",
     "sum by (namespace, app_kubernetes_io_name) (increase(llm_d_epp_request_total[1d]))"),
    # 1b. Shared traffic check, the rule pack's own metric: routing decisions
    #     per EPP over the day. Phase 1 checks 1a and 1b name the same live EPP.
    ("traffic_check.disagg_decision_total",
     "sum by (namespace, app_kubernetes_io_name) (increase(llm_d_epp_disagg_decision_total[1d]))"),
    # 2.  Each EPP's share of all llm-d traffic over the whole day (0..1).
    #     Per-pool shares can be worked out later from 1a and 4.
    ("traffic_share.request_total",
     "sum by (namespace, app_kubernetes_io_name) (increase(llm_d_epp_request_total[1d]))"
     " / scalar(sum(increase(llm_d_epp_request_total[1d])))"),
    # 3a. Which EPP reports which pool: the std-dev gauges carry the
    #     InferencePool in the `name` label. Some EPP builds do not set it.
    ("epp_pool.std_dev_name",
     "group by (namespace, app_kubernetes_io_name, name) "
     "(last_over_time(llm_d_epp_std_dev_kv_cache_utilization[1d]))"),
    # 3b. Fallback: the EPP's ready-servers gauge, every label kept (no `by`),
    #     so whichever label names the pool is in the reply for each EPP.
    ("epp_pool.ready_endpoints",
     "last_over_time(llm_d_epp_ready_endpoints[1d])"),
    # 4.  vLLM servers (distinct pods seen during the day) by their pool label.
    #     Servers with no llm_d_ai_guide label show up with an empty value.
    ("vllm_servers.by_pool_label",
     "count by (namespace, llm_d_ai_guide) ("
     "count by (namespace, llm_d_ai_guide, pod) (last_over_time(vllm:kv_cache_usage_perc[1d])))"),
)

#: The pods form of 1a (router facts, Step 0): the same metric per router
#: pod, with the app label and the served name kept. It takes 1a's place on
#: a day from recording.yaml's `pod_traffic_from` on (see `traffic_form`).
#: Exact text of detectors/core/traffic/questions.py POD_TRAFFIC_QUERY.
EXTRA_QUERIES_POD: tuple[str, str] = (
    "traffic_check.requests_by_pod",
    "sum by (namespace, pod, app_kubernetes_io_name, target_model_name) "
    "(increase(llm_d_epp_request_total[1d]))")
#: The label of the question EXTRA_QUERIES_POD replaces.
LEGACY_TRAFFIC_LABEL = "traffic_check.request_total"

#: Each EPP's endpoint list (issue 177): the servers it routes to, per
#: InferencePool, over the day. The EPP's own pod and app labels are kept,
#: so two EPPs that report the same InferencePool stay apart. Asked from
#: recording.yaml's `endpoint_lists_from` on (see `extra_questions`); from
#: step 2 on, such a day's pools are scoped by it (asks_endpoints). Exact
#: text of detectors/core/traffic/questions.py ENDPOINTS_QUERY.
EXTRA_QUERIES_ENDPOINTS: tuple[str, str] = (
    "epp_endpoints.per_endpoint_queue_size",
    "group by (namespace, pod, app_kubernetes_io_name, name, model_server_endpoint) "
    "(last_over_time(llm_d_epp_per_endpoint_queue_size[1d]))")

#: Retention probe: how many vLLM series have any sample in a window that
#: ends at the probe point. vllm:kv_cache_usage_perc is a gauge every vLLM
#: server always exports (the detectors use it more than any other). The
#: window is filled in per point (see `probe_questions`). Before Dec 2026
#: the probe asked the bare instant form, `count(vllm:kv_cache_usage_perc)`.
PROBE_TEMPLATE = "count(last_over_time(vllm:kv_cache_usage_perc[{window}]))"
#: The start every probe point's query has (old probes' never do).
PROBE_PREFIX = PROBE_TEMPLATE.split("{", 1)[0]
#: The probe's question labels: one per point, and one server-label check
#: per namespace whose pools have a server_label.
PROBE_POINT_LABEL = "retention.window."
SERVER_LABEL_CHECK = "server_label."
#: The server-label check: every label set the namespace's vLLM series
#: carried in the window. pod and instance are left out (unless a pool's
#: server_label names one), so the reply holds a few label sets, not one
#: per pod that ever ran.
SERVER_LABEL_TEMPLATE = ("group without ({drop}) "
                         "(last_over_time(vllm:kv_cache_usage_perc{{{ns}}}[{window}]))")
SERVER_LABEL_DROP = ("instance", "pod")
#: The role-label check (issue #239): the same label-set question, asked for
#: each namespace with a pool but no server-label check (one that has one
#: reads that reply). It tells whether each pool's role_label is on its
#: series, and which label holds prefill/decode when it is not.
ROLE_LABEL_CHECK = "role_label."
#: The values a role label holds on prefill and decode servers.
ROLE_VALUES = ("prefill", "decode")

# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _parse_day(text: str) -> date:
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD day: {text!r}")


def _ts(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _fmt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def moment_for(day: str) -> str:
    """The fixed instant a day is asked about. Owned by lists.py; fallback here."""
    try:
        from ascender.recorder import lists
        fn = getattr(lists, "moment_for", None)
    except Exception:
        fn = None
    if fn is not None:
        return str(fn(day))
    return f"{day}T23:59:59Z"


def atomic_write(path: Path, text: str) -> None:
    files.atomic_write_text(path, text)


def _write_jsonl(path: Path, items: Iterable[Any]) -> None:
    atomic_write(path, "".join(to_json(i) + "\n" for i in items))


def reply_from_dict(d: dict[str, Any]) -> Reply:
    d = dict(d)
    return Reply(question=question_from_dict(d.pop("question")), **d)


def _read_replies(path: Path) -> list[Reply]:
    if not path.is_file():
        return []
    return [reply_from_dict(json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def read_questions(path: Path) -> list[Question]:
    out: list[Question] = []
    seen: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        q = question_from_dict(json.loads(line))
        if q.key() not in seen:
            seen.add(q.key())
            out.append(q)
    return out


def load_cluster(workspace: Path) -> dict[str, Any]:
    import yaml
    path = workspace / "cluster.yaml"
    if not path.is_file():
        raise SystemExit(f"cluster.yaml not found in {workspace}")
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def client_from_workspace(workspace: Path) -> PromClient:
    p = (load_cluster(workspace).get("prometheus") or {})
    return PromClient(PromSettings(url=str(p.get("url") or ""),
                                   token_file=Path(str(p.get("token_file") or "")),
                                   ca_bundle=p.get("ca_bundle")))


def _prom_host(workspace: Path) -> str:
    from urllib.parse import urlsplit
    p = (load_cluster(workspace).get("prometheus") or {})
    return urlsplit(prom.normalize_base_url(str(p.get("url") or ""))).netloc or "(no url)"

# --------------------------------------------------------------------------- #
# Asking a list of questions, safe to run twice
# --------------------------------------------------------------------------- #


def pending(questions: list[Question], replies_path: Path) -> list[Question]:
    done = {r.question.key() for r in _read_replies(replies_path) if r.ok}
    return [q for q in questions if q.key() not in done]


def ask_all(client: PromClient, questions: list[Question], replies_dir: Path, *,
            pause_s: float = DEFAULT_PAUSE_S, out: Callable[[str], None] = print,
            sleep: Callable[[float], None] = time.sleep) -> dict[str, int]:
    """Ask each question without an ok reply, in order. Newest result wins.

    replies.jsonl holds one reply per question (newest). errors.jsonl keeps
    every failed reply ever seen. Both are rewritten with temp + rename.
    """
    replies_path = replies_dir / "replies.jsonl"
    errors_path = replies_dir / "errors.jsonl"
    existing = {r.question.key(): r for r in _read_replies(replies_path)}
    errors = _read_replies(errors_path)
    order = [q.key() for q in questions]
    asked_keys = set(order)
    order += [k for k in existing if k not in asked_keys]  # keep replies to dropped questions

    def flush() -> None:
        _write_jsonl(replies_path, [existing[k] for k in order if k in existing])
        _write_jsonl(errors_path, errors)

    todo = [q for q in questions if not (q.key() in existing and existing[q.key()].ok)]
    stats = {"asked": 0, "ok": 0, "failed": 0, "skipped": len(questions) - len(todo)}
    progress.expect(len(todo))
    try:
        for i, q in enumerate(todo):
            if i:
                sleep(pause_s)
            r = client.ask(q)
            existing[q.key()] = r
            stats["asked"] += 1
            if r.ok:
                stats["ok"] += 1
            else:
                stats["failed"] += 1
                errors.append(r)
                out(f"  failed: {q.tool} {q.label}: {r.error}")
            if stats["asked"] % CHECKPOINT_EVERY == 0:
                flush()
    finally:
        flush()
    return stats

# --------------------------------------------------------------------------- #
# Extra questions
# --------------------------------------------------------------------------- #


#: The EPP's build info (decision R7, Nov 23). llm-d-router sets the gauge
#: llm_d_epp_info, with labels commit and build_ref
#: (RecordInferenceExtensionInfo, cmd/epp/runner/runner.go). One question a
#: day per watched namespace, so the snapshot's versions record can show each
#: EPP pod's commit and build_ref beside its image digest.
EPP_INFO_LABEL = "versions.epp_info"
EPP_INFO_TEMPLATE = ('max by (namespace, pod, commit, build_ref) '
                     '(llm_d_epp_info{{namespace="{namespace}"}})')
#: recording.yaml key: the first data day the build-info question is asked.
#: Absent: never asked. Days before it keep the list they were recorded with,
#: so a stored day does not become due again.
EPP_INFO_FROM = "epp_info_from"


def epp_info_from(workspace: Path | str | None) -> Optional[date]:
    """recording.yaml's `epp_info_from`, or None (not set, or no workspace)."""
    if workspace is None:
        return None
    import yaml
    path = Path(os.path.expanduser(str(workspace))) / "recording.yaml"
    if not path.is_file():
        return None
    value = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get(EPP_INFO_FROM)
    return None if value in (None, "") else date.fromisoformat(str(value))


#: recording.yaml key: the first data day the traffic check's question is
#: asked per router pod (EXTRA_QUERIES_POD). Absent: never. A day that
#: already holds the old question's reply keeps it (see `traffic_form`).
POD_TRAFFIC_FROM = "pod_traffic_from"


def pod_traffic_from(workspace: Path | str | None) -> Optional[date]:
    """recording.yaml's `pod_traffic_from`, or None (not set, or no workspace)."""
    if workspace is None:
        return None
    import yaml
    path = Path(os.path.expanduser(str(workspace))) / "recording.yaml"
    if not path.is_file():
        return None
    value = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get(POD_TRAFFIC_FROM)
    return None if value in (None, "") else date.fromisoformat(str(value))


#: recording.yaml key: the first data day the endpoint-list question
#: (EXTRA_QUERIES_ENDPOINTS) is asked. Absent: never. Days before it keep the
#: list they were recorded with, so a stored day does not become due again.
ENDPOINT_LISTS_FROM = "endpoint_lists_from"

def endpoint_lists_from(workspace: Path | str | None) -> Optional[date]:
    """recording.yaml's `endpoint_lists_from`, or None (not set, or no workspace)."""
    if workspace is None:
        return None
    import yaml
    path = Path(os.path.expanduser(str(workspace))) / "recording.yaml"
    if not path.is_file():
        return None
    value = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get(ENDPOINT_LISTS_FROM)
    return None if value in (None, "") else date.fromisoformat(str(value))

#: A word only the pods text holds, for a quick look before reading replies.
_POD_MARK = "target_model_name"


def _holds(replies: list[Reply], text: str, moment: str) -> bool:
    want = " ".join(text.split())
    return any(" ".join(r.question.query.split()) == want and r.question.kind == "instant"
               and r.question.time == moment for r in replies)


def traffic_form(day: str, workspace: Path | str | None = None) -> str:
    """Which text a day's traffic question is: "legacy" (1a) or "pods"
    (EXTRA_QUERIES_POD). The first that fits:

      1. legacy, when the day's replies already hold 1a's (a pin);
      2. pods, when they hold the pods text (a pin too);
      3. pods, when the day is on or after recording.yaml's pod_traffic_from;
      4. legacy.

    So a stored day keeps the text it was asked, and never becomes due
    again, even if the key is set too early, moved, or taken out."""
    if workspace is None:
        return "legacy"
    start = pod_traffic_from(workspace)
    path = Path(os.path.expanduser(str(workspace))) / "snapshots" / day / "replies" / \
        "replies.jsonl"
    if start is None:
        # No key: only a day that holds the pods text already (the key was
        # set, then taken out) is pods. A quick look at the file first, so
        # a workspace that never set the key parses no reply.
        try:
            raw = path.read_text(encoding="utf-8") if path.is_file() else ""
        except OSError:
            raw = ""
        if _POD_MARK not in raw:
            return "legacy"
    replies = _read_replies(path)
    moment = moment_for(day)
    legacy = dict(EXTRA_QUERIES)[LEGACY_TRAFFIC_LABEL]
    if _holds(replies, legacy, moment):
        return "legacy"
    if _holds(replies, EXTRA_QUERIES_POD[1], moment):
        return "pods"
    if start is None:
        return "legacy"
    return "pods" if _parse_day(day) >= start else "legacy"


def listed_pools(workspace: Path | str, day: str) -> Optional[list[str]]:
    """The pool IDs a day's question list was built with, or None when the
    day has no list of its own yet (then the current cluster.yaml counts).

    A day is recorded for the pools declared when its list was built. A pool
    added to cluster.yaml later never makes a recorded day due again: that
    would re-ask an old day and rewrite its files (decision Q25 widens the
    daily reads from the next run on, not backwards). A day that is still
    due gets its list rebuilt, so it picks up the new pools then.

    Read from the day's own files: config-used/cluster/cluster.yaml (every
    list built since Phase 1), else the recorder's manifest.json (older
    days). A reused list (another day's, re-timed) does not count."""
    snap = Path(os.path.expanduser(str(workspace))) / "snapshots" / day
    if not (snap / "questions.jsonl").is_file():
        return None
    nc_path = snap / "not_collected.json"
    if nc_path.is_file():
        try:
            entries = json.loads(nc_path.read_text(encoding="utf-8"))
        except ValueError:
            entries = []
        if any(isinstance(e, dict) and e.get("what") == "question list" for e in entries):
            return None
    import yaml
    used = snap / "config-used" / "cluster" / "cluster.yaml"
    if used.is_file():
        doc = yaml.safe_load(used.read_text(encoding="utf-8")) or {}
        return [str(p["id"]) for p in doc.get("pools") or [] if p.get("id")]
    man = snap / "manifest.json"
    if man.is_file():
        try:
            pools = json.loads(man.read_text(encoding="utf-8")).get("pools")
        except ValueError:
            pools = None
        if isinstance(pools, list) and pools:
            return [str(p) for p in pools if p != CLUSTER]
    return None


def day_pools(workspace: Path | str, day: str) -> list[dict[str, Any]]:
    """The declared pools (cluster.yaml entries, in its order) a day is
    recorded for: the ones its list was built with (`listed_pools`), else
    every declared pool."""
    pools = load_cluster(Path(os.path.expanduser(str(workspace)))).get("pools") or []
    listed = listed_pools(workspace, day)
    if listed is None:
        return list(pools)
    return [p for p in pools if str(p.get("id")) in set(listed)]


def epp_info_questions(day: str, workspace: Path | str) -> list[Question]:
    """One build-info question per declared pool's namespace (a shared
    namespace is asked once, owned by its first pool), in cluster.yaml order.
    Only the pools the day is recorded for (`day_pools`)."""
    moment, out, seen = moment_for(day), [], set()
    for p in day_pools(workspace, day):
        ns = p.get("namespace")
        if not ns or ns in seen:
            continue
        seen.add(ns)
        out.append(Question(tool="extra", label=EPP_INFO_LABEL,
                            query=EPP_INFO_TEMPLATE.format(namespace=ns), kind="instant",
                            time=moment, pool=str(p["id"])))
    return out


def extra_questions(day: str, workspace: Path | str | None = None) -> list[Question]:
    """The recorder's own extras for one day, all instant at the day's moment:
    the cluster-wide ones (on a pods-form day, `traffic_form`, the traffic
    question per router pod in 1a's place), then (from recording.yaml's
    `endpoint_lists_from` on) each EPP's endpoint list, then (from
    `epp_info_from` on) each watched namespace's EPP build info."""
    moment = moment_for(day)
    pods = traffic_form(day, workspace) == "pods"
    out = [Question(tool="extra", label=label, query=query, kind="instant",
                    time=moment, pool=CLUSTER)
           for label, query in ((EXTRA_QUERIES_POD if pods and label == LEGACY_TRAFFIC_LABEL
                                 else (label, query)) for label, query in EXTRA_QUERIES)]
    lists_start = endpoint_lists_from(workspace)
    if lists_start is not None and _parse_day(day) >= lists_start:
        label, query = EXTRA_QUERIES_ENDPOINTS
        out.append(Question(tool="extra", label=label, query=query, kind="instant",
                            time=moment, pool=CLUSTER))
    start = epp_info_from(workspace)
    if start is not None and _parse_day(day) >= start:
        out += epp_info_questions(day, workspace)
    return out

# --------------------------------------------------------------------------- #
# Retention probe
#
# How a probe point is read. Each point is a time T at the end of a day
# (moment_for, 23:59:59Z). Its question, asked as an instant query at T, is
#     count(last_over_time(vllm:kv_cache_usage_perc[W]))
# where W reaches back to the next older point (the oldest point's W is
# the gap above it). So the windows tile the whole span with no hole: a
# pool that ran for one hour on any day in the span shows up in one window.
# The old probe asked the bare gauge at T, which is empty whenever no pool
# happens to be up at that very moment.
#
# A reply with data says some vLLM sample exists in (T-W, T]. That proves
# Prometheus still holds data at T: retention drops data from the old end
# only, so everything newer than a held sample is held too. It does NOT
# prove data back to T-W (the sample may be the window's newest), so a
# point counts as held from T, never from T-W.
#
# held_from is the OLDEST point with data, even when newer points are
# empty. An empty window after older data is a pool that was off (between
# benchmarks, scaled to 0), not data aged out, because retention only cuts
# the old end. (The old reading stopped at the first empty point, so a few
# idle days hid everything older.) A point that failed (an error, not an
# empty reply) says nothing either way and is skipped.
#
# Why this is conservative: the true retention edge is at or before the
# oldest sample seen, which is at or before held_from. So every time from
# held_from on is held, and the true edge may be up to one window older.
# A 7-day lookback counts as whole (full_7d, and partial_7d false) only
# when it starts at or after held_from; each target day's lookback start is
# a point of its own, so that check is exact for those days. With no point
# holding data, held_from is null and the recorder sets partial_7d.
#
# Why not ask for the oldest sample itself: PromQL has no cheap "oldest
# sample time" (it takes a subquery over every step of the span), and the
# tiled windows already bound it closely enough. Why the vLLM gauge and not
# `up`: vLLM metrics can live in another store with a shorter retention
# (a user-workload Prometheus behind one querier), and the question is how
# far back the vLLM data goes. A pool that did not exist yet reads the same
# as data aged out: either way there is nothing older to read.
# --------------------------------------------------------------------------- #


def probe_target_days(capture_date: date, back: int = PROBE_TARGET_DAYS_BACK) -> list[str]:
    """The finished days the probe reports on: `back` days ending with the
    day before `capture_date` (today is not finished), oldest first."""
    return [(capture_date - timedelta(days=k)).isoformat() for k in range(back, 0, -1)]


def _duration(td: timedelta) -> str:
    """A PromQL range in the largest whole unit: 7d, 12h, 90m, 5s."""
    s = max(1, int(td.total_seconds()))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if s % size == 0:
            return f"{s // size}{unit}"
    return f"{s}s"


def probe_points(capture_date: date, targets: Iterable[str]) -> list[str]:
    """The probe's points, newest first: the ends of PROBE_DAYS_BACK's days,
    and each target day's 7-day lookback start."""
    times = {moment_for((capture_date - timedelta(days=k)).isoformat()) for k in PROBE_DAYS_BACK}
    times |= {_fmt(_ts(moment_for(d)) - LOOKBACK) for d in targets}
    return sorted(times, key=_ts, reverse=True)


def probe_questions(capture_date: date, targets: Optional[Iterable[str]] = None,
                    workspace: Path | str | None = None) -> list[Question]:
    """buildinfo, one windowed question per point (newest first), then, with
    a workspace, one server-label check per namespace (`server_label_questions`)
    and one role-label check per other namespace (`role_label_questions`)."""
    targets = probe_target_days(capture_date) if targets is None else targets
    times = probe_points(capture_date, targets)
    qs = [buildinfo_question()]
    for i, t in enumerate(times):
        if i + 1 < len(times):
            window = _ts(t) - _ts(times[i + 1])
        else:
            window = _ts(times[i - 1]) - _ts(t) if i else timedelta(days=1)
        qs.append(Question(tool="extra", label=PROBE_POINT_LABEL + t[:10],
                           query=PROBE_TEMPLATE.format(window=_duration(window)),
                           kind="instant", time=t))
    if workspace is not None:
        qs += server_label_questions(capture_date, workspace)
        qs += role_label_questions(capture_date, workspace)
    return qs


def _cluster_pools(workspace: Path | str) -> list[dict[str, Any]]:
    """cluster.yaml's pools that name an id and a namespace."""
    pools = load_cluster(Path(os.path.expanduser(str(workspace)))).get("pools") or []
    return [p for p in pools if isinstance(p, dict) and p.get("id") and p.get("namespace")]


def _label_pools(workspace: Path | str) -> list[dict[str, Any]]:
    """cluster.yaml's pools that name a namespace and a server_label."""
    return [p for p in _cluster_pools(workspace) if isinstance(p.get("server_label"), dict)]


def server_label_questions(capture_date: date, workspace: Path | str) -> list[Question]:
    """One question per namespace whose pools have a server_label: the label
    sets its vLLM series carried in the SERVER_LABEL_WINDOW before the end
    of yesterday. One reply checks every pool of the namespace."""
    from detectors.core import scope
    at = moment_for((capture_date - timedelta(days=1)).isoformat())
    by_ns: dict[str, list[dict[str, Any]]] = {}
    for p in _label_pools(workspace):
        by_ns.setdefault(str(p["namespace"]), []).append(p)
    out = []
    for ns, pools in by_ns.items():
        names = {str(p["server_label"].get("name")) for p in pools}
        drop = ", ".join(d for d in SERVER_LABEL_DROP if d not in names)
        out.append(Question(tool="extra", label=SERVER_LABEL_CHECK + ns,
                            query=SERVER_LABEL_TEMPLATE.format(
                                drop=drop, ns=scope.matcher("namespace", ns),
                                window=SERVER_LABEL_WINDOW),
                            kind="instant", time=at, pool=str(pools[0]["id"])))
    return out


def role_label_questions(capture_date: date, workspace: Path | str) -> list[Question]:
    """One question per namespace that holds a pool but gets no server-label
    check: the label sets its vLLM series carried, as `server_label_questions`
    asks them. A namespace with a server-label check needs no second
    question: its role-label check reads that reply."""
    from detectors.core import scope
    at = moment_for((capture_date - timedelta(days=1)).isoformat())
    labelled = {str(p["namespace"]) for p in _label_pools(workspace)}
    out, seen = [], set()
    for p in _cluster_pools(workspace):
        ns = str(p["namespace"])
        if ns in labelled or ns in seen:
            continue
        seen.add(ns)
        out.append(Question(tool="extra", label=ROLE_LABEL_CHECK + ns,
                            query=SERVER_LABEL_TEMPLATE.format(
                                drop=", ".join(SERVER_LABEL_DROP),
                                ns=scope.matcher("namespace", ns), window=SERVER_LABEL_WINDOW),
                            kind="instant", time=at, pool=str(p["id"])))
    return out


def _has_data(r: Reply) -> bool:
    try:
        return r.ok and len(r.body["data"]["result"]) > 0
    except (TypeError, KeyError):
        return False


def _rows(r: Reply) -> list[dict[str, str]]:
    try:
        return [dict(x.get("metric") or {}) for x in r.body["data"]["result"]]
    except (TypeError, KeyError, AttributeError):
        return []


def _version(r: Optional[Reply]) -> Optional[str]:
    try:
        return str(r.body["data"]["version"]) if r and r.ok else None
    except (TypeError, KeyError):
        return None


def _is_point(r: Reply) -> bool:
    q = r.question
    return bool(q.time) and q.label.startswith(PROBE_POINT_LABEL) and q.query.startswith(PROBE_PREFIX)


def reply_counts(replies: list[Reply]) -> dict[str, Any]:
    """How these requests went: ok and failed counts, each HTTP status
    ("no reply" for a network or TLS error), and the first error (already
    scrubbed of the token by prom.py). The probe keeps this for its window
    questions only, so bootstrap status explains a no-data probe from them,
    not from the version or label checks."""
    codes: dict[str, int] = {}
    for r in replies:
        k = str(r.http_status) if r.http_status is not None else "no reply"
        codes[k] = codes.get(k, 0) + 1
    first = next((r.error for r in replies if not r.ok and r.error), None)
    return {"total": len(replies), "ok": sum(1 for r in replies if r.ok),
            "failed": sum(1 for r in replies if not r.ok), "http_status": codes,
            "first_error": first[:300] if first else None}


#: Labels that name a scrape or a pod, not a pool: a last pick to tell pools apart.
_NOT_A_POOL_LABEL = frozenset({"namespace", "pod", "instance", "endpoint", "container", "job",
                               "prometheus", "prometheus_replica", "service", "engine"})


def suggest_server_label(rows: list[dict[str, str]], model: Optional[str] = None
                         ) -> Optional[dict[str, Any]]:
    """A label that tells a namespace's pools apart, from its vLLM series'
    label sets: {name, value (or None), values}. First a label whose value
    is the pool's model (model_name first), then one whose values differ
    across the series and that names no pod or scrape."""
    names = sorted({k for m in rows for k in m if k != "__name__"} - _NOT_A_POOL_LABEL,
                   key=lambda k: (k != "model_name", k))

    def values(k: str) -> list[str]:
        return sorted({m[k] for m in rows if m.get(k)})
    if model:
        model = str(model)
        for k in names:
            for v in values(k):
                if v == model or v.endswith("/" + model) or model.endswith("/" + v):
                    return {"name": k, "value": v, "values": values(k)}
    varying = [k for k in names if len({m.get(k, "") for m in rows}) > 1]
    varying.sort(key=lambda k: (not all(m.get(k) for m in rows), k != "model_name", k))
    return {"name": varying[0], "value": None, "values": values(varying[0])} if varying else None


def _few(items: list[str], n: int = 8) -> str:
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


def check_server_label(pool_id: str, namespace: str, name: str, value: str,
                       r: Optional[Reply], model: Optional[str] = None) -> dict[str, Any]:
    """One pool's server-label check, from its namespace's label sets.

    state: "matches"; "no_match" (the namespace has vLLM series, none with
    name=value, and either no series carries the label name at all, or a
    series carries this pool's model under another label: every pool
    question matches nothing); "not_seen" (the series carry the label name,
    only with other values: this pool may just have been off, so it is not
    called wrong); "no_series" (none at all in the window, for example
    every pool scaled to 0, so the label cannot be checked yet, and is not
    called wrong); "unknown" (the question failed, or was not asked)."""
    out: dict[str, Any] = {"namespace": namespace, "name": name, "value": value,
                           "window": SERVER_LABEL_WINDOW, "at": r.question.time if r else None}
    if r is None or not r.ok:
        why = "not asked" if r is None else f"the check failed: {r.error}"
        return {**out, "state": "unknown", "why": why}
    rows = _rows(r)
    if not rows:
        return {**out, "state": "no_series",
                "why": f"no vLLM series in {namespace} in the {SERVER_LABEL_WINDOW} before "
                       f"{out['at']}, so {name}={value} cannot be checked yet"}
    labels = sorted({k for m in rows for k in m if k != "__name__"})
    out["labels"] = labels
    hits = [m for m in rows if m.get(name) == value]
    if hits:
        return {**out, "state": "matches", "series": len(hits),
                "why": f"{name}={value} matches the vLLM series in {namespace}"}
    seen = sorted({m[name] for m in rows if m.get(name)})
    s = suggest_server_label(rows, model)
    if seen and not (s and s["value"]):
        # Other pools' series carry the label, and nothing points at this
        # pool's own series: it may have been off (scaled to 0) all week.
        return {**out, "state": "not_seen", "seen_values": seen, "suggest": s,
                "why": f"no vLLM series in {namespace} carried {name}={value} in the "
                       f"{SERVER_LABEL_WINDOW} before {out['at']}; its {name} values are: "
                       f"{_few(seen)}. Pool {pool_id} may have been off, so the label is not "
                       "called wrong"}
    why = (f"no vLLM series in {namespace} carries {name}={value}, so every question for "
           f"pool {pool_id} matches nothing. ")
    why += (f"Its {name} values are: {_few(seen)}. " if seen else
            f"The series carry no {name} label (pod labels are not copied onto the metrics). ")
    why += f"The series carry: {_few(labels, 12)}."
    if s:
        arg = f"{pool_id}={s['name']}={s['value'] or 'VALUE'}"
        why += (f" {s['name']} tells the pools apart" +
                (f"; {s['value']} looks like this pool's." if s["value"] else
                 f" (VALUE is one of: {_few(s['values'])})."))
    else:
        arg = f"{pool_id}=LABEL=VALUE"
        why += " No label on the series tells this namespace's pools apart."
    fix = ("ascender cluster change draft --why 'the server label matches no vLLM series' "
           f"--by NAME --set-server-label {shlex.quote(arg)}")
    return {**out, "state": "no_match", "seen_values": seen, "suggest": s, "fix": fix,
            "why": why}


def read_server_labels(replies: list[Reply], pools: Iterable[dict[str, Any]]
                       ) -> dict[str, dict[str, Any]]:
    """Each pool with a server_label: its check (`check_server_label`).
    `pools`: every pool of cluster.yaml, so "shared" can say whether the
    pool's namespace holds another pool. A pool alone in its namespace is
    scoped by namespace only, so its server_label is not used."""
    pools = list(pools)
    by_label = {r.question.label: r for r in replies
                if r.question.label.startswith(SERVER_LABEL_CHECK)}
    per_ns: dict[str, int] = {}
    for p in pools:
        if isinstance(p, dict) and p.get("id") and p.get("namespace"):
            per_ns[str(p["namespace"])] = per_ns.get(str(p["namespace"]), 0) + 1
    out = {}
    for p in pools:
        sl = p.get("server_label")
        if not isinstance(sl, dict) or not p.get("id") or not p.get("namespace"):
            continue
        ns = str(p["namespace"])
        out[str(p["id"])] = check_server_label(
            str(p["id"]), ns, str(sl.get("name") or ""), str(sl.get("value") or ""),
            by_label.get(SERVER_LABEL_CHECK + ns), p.get("model"))
        out[str(p["id"])]["shared"] = per_ns.get(ns, 0) > 1
    return out


def suggest_role_label(rows: list[dict[str, str]], skip: str = ""
                       ) -> Optional[dict[str, Any]]:
    """The label on these vLLM series that holds prefill or decode: {name,
    values}, or None. A name that ends in `role` comes first."""
    names = sorted({k for m in rows for k in m if k not in ("__name__", skip)}
                   - _NOT_A_POOL_LABEL, key=lambda k: (not k.endswith("role"), k))
    for k in names:
        values = sorted({m[k] for m in rows if m.get(k)})
        if set(values) & set(ROLE_VALUES):
            return {"name": k, "values": values}
    return None


def check_role_label(pool_id: str, namespace: str, role_label: str, r: Optional[Reply], *,
                     server_label: Optional[Mapping[str, Any]] = None,
                     expected_roles: Iterable[str] = ()) -> dict[str, Any]:
    """One pool's role-label check (issue #239), from its namespace's label
    sets: is the pool's role_label on its vLLM series? With a server_label
    that some series carry, only those series are read.

    state: "matches" (the series carry the label); "no_match" (they do
    not, and another label holds prefill or decode, or cluster.yaml's
    expected_pods names one: every role-filtered rule reads nothing);
    "no_roles" (no label holds a role, and the pool expects none: servers
    with no prefill/decode split, not a problem); "no_series" (no vLLM
    series in the window, so it cannot be checked yet); "unknown" (the
    question failed, or was not asked)."""
    out: dict[str, Any] = {"namespace": namespace, "name": role_label,
                           "window": SERVER_LABEL_WINDOW, "at": r.question.time if r else None}
    if r is None or not r.ok:
        why = "not asked" if r is None else f"the check failed: {r.error}"
        return {**out, "state": "unknown", "why": why}
    rows = _rows(r)
    if isinstance(server_label, Mapping):
        mine = [m for m in rows
                if m.get(str(server_label.get("name"))) == str(server_label.get("value"))]
        rows = mine or rows
    if not rows:
        return {**out, "state": "no_series",
                "why": f"no vLLM series in {namespace} in the {SERVER_LABEL_WINDOW} before "
                       f"{out['at']}, so the role label {role_label} cannot be checked yet"}
    seen = sorted({m[role_label] for m in rows if m.get(role_label)})
    if seen:
        return {**out, "state": "matches", "values": seen,
                "why": f"the vLLM series carry {role_label} ({_few(seen)})"}
    s = suggest_role_label(rows, role_label)
    wanted = sorted(set(expected_roles) & set(ROLE_VALUES))
    if s is None and not wanted:
        return {**out, "state": "no_roles",
                "why": f"no label on the vLLM series in {namespace} holds prefill or decode, "
                       f"and cluster.yaml expects no such role for pool {pool_id}"}
    why = (f"no vLLM series of pool {pool_id} in {namespace} carries its role label "
           f"{role_label}, so every rule that reads one role (prefill or decode) reads "
           "nothing for it. ")
    if s:
        why += (f"Its servers' role is in {s['name']} ({_few(s['values'])}).")
        fix = (f"set `role_label: {s['name']}` on pool {pool_id} in cluster.yaml (the "
               "owner's change)")
    else:
        why += (f"cluster.yaml expects {', '.join(wanted)} servers, but no label on the "
                f"series holds a role. The series carry: "
                f"{_few(sorted({k for m in rows for k in m if k != '__name__'}), 12)}.")
        fix = (f"find the label that holds the role on pool {pool_id}'s vLLM series and set "
               "it as `role_label` in cluster.yaml (the owner's change)")
    return {**out, "state": "no_match", "suggest": s, "fix": fix, "why": why}


def read_role_labels(replies: list[Reply], pools: Iterable[dict[str, Any]]
                     ) -> dict[str, dict[str, Any]]:
    """Each pool's role-label check (`check_role_label`), from its
    namespace's server-label reply, else its role-label reply."""
    from detectors.core import scope
    by_label = {r.question.label: r for r in replies
                if r.question.label.startswith((SERVER_LABEL_CHECK, ROLE_LABEL_CHECK))}
    out = {}
    for p in pools:
        if not isinstance(p, dict) or not p.get("id") or not p.get("namespace"):
            continue
        ns = str(p["namespace"])
        r = by_label.get(SERVER_LABEL_CHECK + ns) or by_label.get(ROLE_LABEL_CHECK + ns)
        ep = p.get("expected_pods")
        out[str(p["id"])] = check_role_label(
            str(p["id"]), ns, str(p.get("role_label") or scope.DEFAULT_ROLE_LABEL), r,
            server_label=p.get("server_label"),
            expected_roles=[str(k) for k in ep] if isinstance(ep, dict) else ())
    return out


def summarize_probe(replies: list[Reply], targets: Iterable[str], captured_at: str, *,
                    questions: Optional[list[Question]] = None,
                    pools: Optional[Iterable[dict[str, Any]]] = None) -> dict[str, Any]:
    """probe.json. `questions`: only replies to these count (the folder can
    hold replies to an older probe's questions). `pools`: check their
    server labels and role labels too. See the comment above for how a
    point is read."""
    if questions is not None:
        keys = {q.key() for q in questions}
        replies = [r for r in replies if r.question.key() in keys]
    points = sorted((r for r in replies if _is_point(r)), key=lambda r: _ts(r.question.time),
                    reverse=True)
    with_data = [r for r in points if _has_data(r)]
    held_from: Optional[str] = with_data[-1].question.time if with_data else None
    first_gap = next(({"time": r.question.time, "ok": r.ok, "error": r.error}
                      for r in points if not _has_data(r)), None)
    idle = [r.question.time for r in points
            if r.ok and not _has_data(r) and held_from and _ts(r.question.time) > _ts(held_from)]
    oldest_day = None
    if held_from:
        t = _ts(held_from)
        d = t.date() if t.time() == datetime.min.time() else t.date() + timedelta(days=1)
        oldest_day = d.isoformat()
    days = {}
    for d in targets:
        start = _fmt(_ts(moment_for(d)) - LOOKBACK)
        days[d] = {"window_start": start,
                   "full_7d": bool(held_from) and _ts(start) >= _ts(held_from)}
    bi = next((r for r in replies if r.question.label == prom.BUILDINFO_LABEL), None)
    doc = {
        "captured_at": captured_at,
        "reading": "window",                 # each point asks about the window ending there
        "held_from": held_from,              # oldest probe point with data: held from here on
        "newest_with_data": with_data[0].question.time if with_data else None,
        "oldest_day_fully_held": oldest_day,
        "first_missing_point": first_gap,    # newest probe point with no data (or an error)
        "idle_points": idle,                 # empty, but newer than held data: pools were off
        "prometheus_version": _version(bi),
        "replies": reply_counts(points),   # the points only: why no data was found
        "other_failures": [{"label": r.question.label, "error": (r.error or "")[:300]}
                           for r in replies if not _is_point(r) and not r.ok],
        "points": [{"label": r.question.label, "time": r.question.time, "ok": r.ok,
                    "query": r.question.query, "has_data": _has_data(r)}
                   for r in sorted(points, key=lambda r: _ts(r.question.time))],
        "days": days,
    }
    if pools is not None:
        pools = list(pools)
        doc["server_labels"] = read_server_labels(replies, pools)
        doc["role_labels"] = read_role_labels(replies, pools)
    return doc


def utc_days_after(day: Optional[date]) -> Optional[str]:
    """`after 00:00 UTC on <day+1> (<local>), plus a few minutes ...`, or None."""
    if day is None:
        return None
    from ascender import utc_days
    return utc_days.after_day_words(day)


def probe_lines(summary: dict[str, Any], capture_date: Optional[date] = None) -> list[str]:
    """What a probe found, in plain words."""
    out = []
    held, oldest = summary.get("held_from"), summary.get("oldest_day_fully_held")
    counts = summary.get("replies") or {}
    if held:
        out.append(f"vLLM data is held from about {held} on: the oldest probe point with "
                   "data. The true edge may be a little older (the probe checks a few points).")
        if capture_date is not None and oldest and oldest >= capture_date.isoformat():
            from ascender import utc_days
            out.append(f"Oldest day fully held: none finished yet ({oldest} is today; days "
                       "are UTC). Only the newest point has data: the pools are new or were "
                       "off before. Run the probe again "
                       f"{utc_days.after_day_words(date.fromisoformat(oldest))}. "
                       + utc_days.PART_DAY_WHY)
        else:
            out.append(f"Oldest day fully held: {oldest}.")
        idle = summary.get("idle_points") or []
        if idle:
            out.append(f"No vLLM data at {len(idle)} newer point(s) ({_few(idle, 4)}): the "
                       "pools were off then. That is not data aged out: Prometheus drops "
                       "only the oldest data.")
    elif counts.get("total") and not counts.get("failed"):
        out.append("Prometheus answered every window question, but holds no vLLM data at any "
                   "probe point: no vLLM server ran in those windows, or its metrics are not "
                   "scraped. The probe looks only at finished days (UTC days, up to the end "
                   "of yesterday), so run it again "
                   + (utc_days_after(capture_date) or "tomorrow")
                   + ", once a server has run.")
    elif counts.get("failed"):
        out.append(f"No vLLM data found: {counts['failed']} of {counts['total']} window "
                   f"questions failed. First error: {counts.get('first_error')}")
    else:
        out.append("No data found at any probe point. Check the failures above.")
    for d, info in (summary.get("days") or {}).items():
        verdict = ("full 7-day lookback" if info["full_7d"]
                   else "PARTIAL 7d (window starts before the data known to be held)")
        out.append(f"  {d}: reads back to {info['window_start']}: {verdict}")
    for f in summary.get("other_failures") or []:
        out.append(f"Note: {f['label']} failed: {f['error'] or 'no error text'}")
    for pid, c in (summary.get("server_labels") or {}).items():
        lab = f"{c['name']}={c['value']}"
        if c["state"] == "matches":
            out.append(f"Pool {pid}: server label {lab} matches its vLLM series.")
        elif c["state"] == "no_match" and c.get("shared") is False:
            out.append(f"Pool {pid}: server label {lab} matches no vLLM series, but the pool "
                       "is alone in its namespace, so its questions do not use it: "
                       f"{c['why']}")
        elif c["state"] == "no_match":
            out.append(f"Pool {pid}: PROBLEM: {c['why']} To fix it: `{c['fix']}`, then the "
                       "owner's go, then the probe again.")
        elif c["state"] == "not_seen":
            out.append(f"Pool {pid}: server label {lab} was not seen: {c['why']}. The probe "
                       "checks again on its next run.")
        elif c["state"] == "no_series":
            out.append(f"Pool {pid}: server label {lab} cannot be checked yet: {c['why']}. "
                       "The probe checks again on its next run.")
        else:
            out.append(f"Pool {pid}: server label {lab} was not checked: {c['why']}.")
    for pid, c in (summary.get("role_labels") or {}).items():
        if c["state"] == "matches":
            out.append(f"Pool {pid}: role label {c['name']} matches its vLLM series "
                       f"({_few(c.get('values') or [])}).")
        elif c["state"] == "no_match":
            out.append(f"Pool {pid}: PROBLEM: {c['why']} To fix it: {c['fix']}, then the "
                       "probe again.")
    return out


def probe_retention(workspace: Path | str, *, client: Optional[PromClient] = None,
                    capture_date: Optional[date] = None,
                    targets: Optional[Iterable[str]] = None,
                    pause_s: float = DEFAULT_PAUSE_S, out: Callable[[str], None] = print,
                    sleep: Callable[[float], None] = time.sleep,
                    server_labels: bool = False) -> dict[str, Any]:
    """Ask the probe's questions and write snapshots/_probe/<day>/probe.json.
    `server_labels`: also check each pool's server_label and role_label (one
    question per namespace); `ascender record probe` does."""
    workspace = Path(os.path.expanduser(str(workspace)))
    from ascender.bootstrap import fastscope
    try:
        host = _prom_host(workspace)
    except Exception:  # noqa: BLE001 - the probe's own error says it better
        host = None
    fastscope.gate_read(workspace, "the Prometheus probe", host=host)
    capture_date = capture_date or datetime.now(timezone.utc).date()
    targets = probe_target_days(capture_date) if targets is None else list(targets)
    folder = workspace / "snapshots" / "_probe" / capture_date.isoformat()
    qs = probe_questions(capture_date, targets, workspace if server_labels else None)
    pools = _cluster_pools(workspace) if server_labels else None
    _write_jsonl(folder / "questions.jsonl", qs)
    client = client or client_from_workspace(workspace)
    stats = ask_all(client, qs, folder / "replies", pause_s=pause_s, out=out, sleep=sleep)
    summary = summarize_probe(_read_replies(folder / "replies" / "replies.jsonl"), targets,
                              prom.now_rfc3339(), questions=qs, pools=pools)
    summary["stats"] = stats
    atomic_write(folder / "probe.json", json.dumps(summary, indent=2, sort_keys=True) + "\n")
    out(f"Probe saved in {folder}")
    out(f"Prometheus version: {summary['prometheus_version'] or 'unknown'}")
    for line in probe_lines(summary, capture_date):
        out(line)
    return summary


def probe_docs(workspace: Path) -> list[dict[str, Any]]:
    """Every saved probe.json, newest first."""
    root = Path(workspace) / "snapshots" / "_probe"
    found = sorted(root.glob("*/probe.json")) if root.is_dir() else []
    return [json.loads(p.read_text(encoding="utf-8")) for p in reversed(found)]


def latest_probe(workspace: Path) -> Optional[dict[str, Any]]:
    docs = probe_docs(workspace)
    # The newest probe that found data. A probe whose every question failed
    # (an expired token) says nothing about how far back data goes.
    for doc in docs:
        if doc.get("held_from"):
            return doc
    return docs[0] if docs else None


def newest_probe(workspace: Path) -> Optional[dict[str, Any]]:
    """The newest probe of all, data or not: to explain why it found none."""
    docs = probe_docs(workspace)
    return docs[0] if docs else None


def latest_server_labels(workspace: Path) -> dict[str, dict[str, Any]]:
    """Each pool's newest server-label check (one that got an answer, if any
    did), with the probe's captured_at. Old probes have none."""
    out: dict[str, dict[str, Any]] = {}
    for doc in probe_docs(workspace):
        for pid, c in (doc.get("server_labels") or {}).items():
            if pid not in out or (out[pid]["state"] == "unknown" and c.get("state") != "unknown"):
                out[pid] = {**c, "captured_at": doc.get("captured_at")}
    return out


def latest_role_labels(workspace: Path) -> dict[str, dict[str, Any]]:
    """Each pool's newest role-label check (one that got an answer, if any
    did), with the probe's captured_at. Probes before issue #239 have none."""
    out: dict[str, dict[str, Any]] = {}
    for doc in probe_docs(workspace):
        for pid, c in (doc.get("role_labels") or {}).items():
            if pid not in out or (out[pid]["state"] == "unknown" and c.get("state") != "unknown"):
                out[pid] = {**c, "captured_at": doc.get("captured_at")}
    return out

# --------------------------------------------------------------------------- #
# One data day
# --------------------------------------------------------------------------- #


def day_questions(day: str, workspace: Path) -> list[Question]:
    """Questions for a day, in asking order: buildinfo, the file's list, then extras."""
    path = workspace / "snapshots" / day / "questions.jsonl"
    if not path.is_file():
        raise FileNotFoundError(f"no question list for {day}: {path} (run the lists step first)")
    return [buildinfo_question()] + read_questions(path) + extra_questions(day, workspace)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def hash_folder(folder: Path) -> dict[str, str]:
    out = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file() and p.name != "manifest.json" and not p.name.startswith(".tmp-"):
            out[p.relative_to(folder).as_posix()] = _sha256(p)
    return out


def build_manifest(day: str, workspace: Path, questions: list[Question]) -> Manifest:
    folder = workspace / "snapshots" / day
    cluster = load_cluster(workspace)
    replies = {r.question.key(): r for r in _read_replies(folder / "replies" / "replies.jsonl")}
    moment = moment_for(day)
    not_collected: list[dict[str, str]] = []

    nc_path = folder / "not_collected.json"  # left by the lists step, if any
    if nc_path.is_file():
        # Only the lists step's own entries (no "pool" key). The snapshot
        # record (ascender.snapshot) writes the full list into the same file,
        # tagged by pool; reading those back would count old failures again.
        not_collected.extend(e for e in json.loads(nc_path.read_text(encoding="utf-8"))
                             if isinstance(e, dict) and "pool" not in e)

    variables: dict[str, str] = {}
    vpath = folder / "variables.json"
    if vpath.is_file():
        variables = json.loads(vpath.read_text(encoding="utf-8"))
    else:
        not_collected.append({"what": "variables", "why": "variables.json not found"})

    for q in questions:
        r = replies.get(q.key())
        if r is None:
            not_collected.append({"what": f"{q.tool}:{q.label}", "why": "never asked"})
        elif not r.ok:
            not_collected.append({"what": f"{q.tool}:{q.label}", "why": r.error or "failed"})

    probe = latest_probe(workspace)
    window_start = _ts(moment) - LOOKBACK
    if probe is None or not probe.get("held_from"):
        partial = True
        not_collected.append({"what": "retention probe",
                              "why": "no probe result with data; partial_7d set to true to be safe"})
    else:
        partial = window_start < _ts(probe["held_from"])

    pools = sorted({str(p.get("id")) for p in cluster.get("pools") or [] if p.get("id")}
                   | {q.pool for q in questions})
    stamps = sorted(r.captured_at for r in replies.values())
    bi = replies.get(buildinfo_question().key())
    return Manifest(
        snap_id=day,
        cluster_id=str(cluster.get("cluster_id") or ""),
        pools=pools,
        moment=moment,
        captured_from=stamps[0] if stamps else None,
        captured_to=stamps[-1] if stamps else None,
        prometheus_version=_version(bi),
        variables=variables,
        partial_7d=partial,
        not_collected=not_collected,
        files=hash_folder(folder),
    )


def asks_endpoints(day: str, workspace: Path | str | None = None) -> bool:
    """True when the day's extras hold the endpoint-list question (from
    recording.yaml's `endpoint_lists_from` on)."""
    want = " ".join(EXTRA_QUERIES_ENDPOINTS[1].split())
    return any(" ".join(q.query.split()) == want for q in extra_questions(day, workspace))


def endpoints_read(day: str, workspace: Path | str) -> bool:
    """True when the day's saved replies hold a readable answer to the
    endpoint-list question (a reply that is ok and holds rows). Saved
    replies keep an ok answer (a later failure never replaces it), so once
    True it stays True."""
    from detectors.core import replies as core_replies
    from detectors.core import traffic as core_traffic
    path = Path(os.path.expanduser(str(workspace))) / "snapshots" / day / "replies" \
        / "replies.jsonl"
    want = " ".join(EXTRA_QUERIES_ENDPOINTS[1].split())
    moment = moment_for(day)
    for r in core_replies.read_replies(path):
        if " ".join(r.question.query.split()) != want or r.question.kind != "instant" \
                or r.question.time != moment:
            continue
        if r.ok and core_traffic.read_rows(r)[0] is not None:
            return True
    return False


def traffic_questions_first(day: str, workspace: Path | str | None = None) -> list[Question]:
    """The day's shared traffic questions (among its extras, in the day's
    form, `traffic_form`): which EPP carried each pool's traffic, and which
    pool each EPP reports. From recording.yaml's `endpoint_lists_from` on,
    also each EPP's endpoint list: the day's list scopes each pool by it
    (issue 177 step 2)."""
    from detectors.core import traffic as core_traffic
    wanted = {" ".join(q.split()) for _k, q in
              core_traffic.tool_questions(traffic_form(day, workspace))}
    wanted.add(" ".join(EXTRA_QUERIES_ENDPOINTS[1].split()))
    return [q for q in extra_questions(day, workspace) if " ".join(q.query.split()) in wanted]


def ask_traffic_first(day: str, workspace: Path | str, *, client: Optional[PromClient] = None,
                      pause_s: float = DEFAULT_PAUSE_S, out: Callable[[str], None] = print,
                      sleep: Callable[[float], None] = time.sleep) -> dict[str, int]:
    """Ask the shared traffic questions before the day's list is built, so
    the list asks the EPPs the tools will really use that day
    (lists.cluster_for_day; decisions C2/C4), and (from
    `endpoint_lists_from` on) each EPP's endpoint list, so the list scopes
    each pool by the servers its EPPs route to (issue 177 step 2). They are
    already among the day's extras: record_day finds them answered and does
    not ask again."""
    workspace = Path(os.path.expanduser(str(workspace)))
    _parse_day(day)
    folder = workspace / "snapshots" / day
    client = client or client_from_workspace(workspace)
    qs = traffic_questions_first(day, workspace)
    out(f"Traffic first for {day}: {len(qs)} shared questions")
    return ask_all(client, qs, folder / "replies", pause_s=pause_s, out=out, sleep=sleep)


def record_day(day: str, workspace: Path | str, *, client: Optional[PromClient] = None,
               pause_s: float = DEFAULT_PAUSE_S, out: Callable[[str], None] = print,
               sleep: Callable[[float], None] = time.sleep) -> Manifest:
    workspace = Path(os.path.expanduser(str(workspace)))
    _parse_day(day)
    folder = workspace / "snapshots" / day
    questions = day_questions(day, workspace)
    extras = [q for q in questions if q.tool == "extra"]
    _write_jsonl(folder / "questions-extra.jsonl", extras)
    client = client or client_from_workspace(workspace)
    out(f"Recording {day}: {len(questions)} questions at {moment_for(day)}")
    stats = ask_all(client, questions, folder / "replies", pause_s=pause_s, out=out, sleep=sleep)
    manifest = build_manifest(day, workspace, questions)
    atomic_write(folder / "manifest.json", json.dumps(
        json.loads(to_json(manifest)), indent=2, sort_keys=True) + "\n")
    probe = latest_probe(workspace)
    if probe and _ts(probe["captured_at"]) < datetime.now(timezone.utc) - timedelta(hours=24):
        out(f"  note: the retention probe is from {probe['captured_at']}; data ages out daily, "
            "so partial_7d may be too hopeful. Re-run the probe to refresh it.")
    out(f"  asked {stats['asked']} (ok {stats['ok']}, failed {stats['failed']}), "
        f"skipped {stats['skipped']} already ok. partial_7d={manifest.partial_7d}. "
        f"Not collected: {len(manifest.not_collected)}.")
    return manifest

# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

REFUSED = 2


def _days_between(a: date, b: date) -> list[str]:
    if b < a:
        raise SystemExit("--to is before --from")
    return [(a + timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]


def _preview_day(day: str, workspace: Path) -> Optional[int]:
    try:
        qs = day_questions(day, workspace)
    except FileNotFoundError as exc:
        print(f"  {day}: {exc}")
        return None
    n = len(pending(qs, workspace / "snapshots" / day / "replies" / "replies.jsonl"))
    print(f"  {day}: {n} requests ({len(qs)} questions, {len(qs) - n} already have an ok reply)")
    return n


def _refuse(total: int, workspace: Path, pause_s: float = DEFAULT_PAUSE_S,
            parallel: int = 1) -> int:
    """The preview's last lines. `parallel`: the most requests the command
    has open at once (the raw data export's chunks: the workspace's
    prometheus.max_parallel_requests; every other read: 1)."""
    print(f"Not sending anything. This would send {total} GET requests, "
          f"{pace.words(pause_s, parallel)}, to {_prom_host(workspace)}.")
    print("Re-run with --confirm to send them.")
    return REFUSED


def _cmd_probe(args: argparse.Namespace) -> int:
    ws = Path(os.path.expanduser(args.workspace))
    qs = probe_questions(datetime.now(timezone.utc).date(), workspace=ws)
    n = len(qs)
    k = sum(1 for q in qs if q.label.startswith(SERVER_LABEL_CHECK))
    rl = sum(1 for q in qs if q.label.startswith(ROLE_LABEL_CHECK))
    w = sum(1 for q in qs if q.label.startswith(PROBE_POINT_LABEL))
    if not args.confirm:
        print(f"Retention probe: 1 version question, {w} small questions, each about a "
              "window of vLLM data"
              + (f", and {k} server-label check(s), one per namespace whose pools have a "
                 "server_label" if k else "")
              + (f", and {rl} role-label check(s), one per other namespace with a pool"
                 if rl else "") + ".")
        return _refuse(n, ws, args.pause)
    try:
        probe_retention(ws, pause_s=args.pause, server_labels=True)
    except ValueError as exc:      # the fast path's read scope refuses here too
        print(f"STOPPED: {exc}")
        return 2
    return 0


def _run_days(days: list[str], args: argparse.Namespace) -> int:
    ws = Path(os.path.expanduser(args.workspace))
    counts = {d: _preview_day(d, ws) for d in days}
    total = sum(n for n in counts.values() if n is not None)
    if not args.confirm:
        return _refuse(total, ws, args.pause)
    bad = 0
    for d in days:  # oldest first
        if counts[d] is None:
            bad += 1
            continue
        record_day(d, ws, pause_s=args.pause)
    return 1 if bad else 0


def _cmd_day(args: argparse.Namespace) -> int:
    return _run_days([args.day.isoformat()], args)


def _cmd_days(args: argparse.Namespace) -> int:
    return _run_days(_days_between(args.from_day, args.to_day), args)


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--workspace", default=DEFAULT_WORKSPACE,
                   help="workspace folder (default: $ASCENDER_WORKSPACE, else the current "
                        "folder when it holds a cluster.yaml)")
    p.add_argument("--confirm", action="store_true",
                   help="actually send the requests (without it, only print how many)")
    p.add_argument("--pause", type=float, default=DEFAULT_PAUSE_S,
                   help="seconds between requests (default %(default)s; shorter only when "
                        "cluster.yaml's prometheus.min_pause_s allows it)")


def register(sub: "argparse._SubParsersAction") -> None:
    p = sub.add_parser("probe", help="find how far back Prometheus keeps data (first real read)")
    _common(p)
    p.set_defaults(func=_cmd_probe)

    p = sub.add_parser("day", help="ask one day's saved questions and save the replies")
    p.add_argument("--day", required=True, type=_parse_day, help="data day, YYYY-MM-DD")
    _common(p)
    p.set_defaults(func=_cmd_day)

    p = sub.add_parser("days", help="record a range of days, oldest first")
    p.add_argument("--from", dest="from_day", required=True, type=_parse_day)
    p.add_argument("--to", dest="to_day", required=True, type=_parse_day)
    _common(p)
    p.set_defaults(func=_cmd_days)

