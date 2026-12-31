"""The floor and the toolbox: a few facts a study of a finding always has,
and checks the agent may call (the cheap-loop plan, phase 2).

The code makes facts; the agent chooses where to look. A study may only
cite a number that sits in a file, so each check here does the math on
saved data and writes a file the study can cite. None of them names a
cause, and none of them reads the cluster: they read only the workspace's
saved snapshots and records.

**The floor** (`ascender case floor ID`): three checks, run for every
finding before its plan is written (`ascender move-on` names the step
`floor`, between Open and the plan; it needs no approval).

    onset    When did it start? Which hours? The finding's flags and their
             days, the goal's SLO windows missed each day (verdict/goals.json),
             and the measure hour by hour against the same hour on the
             saved days before
    spread   Every server or some? Which nodes? Each server's measure on the
             flagged days against the servers of its role before (or its
             peers, with no day before), and the nodes of the ones that are
             off (pods.json)
    change   Restarts, pod starts, node moves, warning events, image and
             setting changes near the start (pods.json, events.json,
             changes/<day>.json), Deployment rollouts (the revision on
             each saved deployments.json), and what the change record
             could not see

It writes `cases/ID/floor.json` and the same file as `floor.json` in each
of the finding's studies.

The floor is named, not enforced, on purpose: `ascender move-on` names the
`floor` step while floor_due says it is due, so a session that follows it
runs the floor before the plan, but `ascender case plan` does not refuse a
plan without it. The floor's facts are a help to the plan, not a gate on
it: a plan written without them is still checked and approved as any plan
is (a person's go or the standing rule's), and the guards on the outcome
are the leads list's (ascender.cases.leads) and the exits'
(ascender.cases.exits).

**The toolbox** (`ascender case check ID --tool T`): one check, when the
agent's own judgment says it helps. Each writes
`<study>/checks/<n>-<tool>.json`.

    load-and-mix  Did load, prompt length, output length, new (uncached)
                  prompt text, or one sender's or tier's share change?
    router        Did work spread less evenly over the servers? The router's
                  own ready and stale servers, when it has them
    measurement   Did what is counted change? The routers in use, the saved
                  metric names, what was not saved, the goal's windows not
                  read, gaps in the measure
    compare       Any saved series: these servers against those, or these
                  hours (or days) against those. One thing differs unless
                  more are asked: servers alone are against the other
                  servers of their role; with hours or days, the servers
                  stay the same

**Facts.** Each check's file has a `facts` list. Each fact:

    {"what": "<plain words>", "value": <a number or a text>,
     "file": "<the file that holds the value>", "field": "<where in it>"}

A fact the check worked out cites the check's own file (its path inside
the study: `floor.json`, `checks/2-router.json`) and the field that holds
the value. A fact read from a saved file cites that file by its absolute
path, as a study cites snapshot data (skills/investigation/references/
telemetry.md). So a file is tied to the workspace's place: it names it
(`workspace`), and the floor is due again when the workspace has moved.
Every cited file is checked before it is kept: a snapshot file with
`validate_answer.snapshot_problem` (it must be listed in its snapshot's
snapshot.json, with the same sha256), and the value must be in the file
(`validate_answer.file_contains`; for the check's own file, at the field).
A fact that fails moves to `not_cited`, with why. So each fact can go into
an answer's claims as it is.

How the numbers are made. The measure is read per hour (the window reader,
ascender/windows.py, and the step reader, ascender/steps.py). A histogram
gives a quantile (the goal's, else p90) of its buckets added up; a counter
its increase per hour (per server and hour, when read per server); a gauge
its mean. "Off" means at least a quarter higher or lower than what it is
compared with (OFF); the onset counts higher and lower hours apart, and
starts at the first hour that moved the way the flag days did. Missing is
never zero: what can't be read is in `not_known`, with why. A counter
summed over the servers has an hour only when every server running then
(pods.json) was read, and a day's total only when the whole day was; a
count (hours off, changes seen, nodes) says over what it was read.

The checks are generic: no pool, sender, router or cluster name is in this
file. They work on pools of any shape (one server, no prefill/decode split,
no router) and say what they could not read.

Stdlib only at import, so `ascender move-on` can ask `floor_due`
without loading the readers.
"""
from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

FLOOR_SCHEMA = "floor/1"
CHECK_SCHEMA = "survey-check/1"
FLOOR_FILE = "floor.json"
CHECKS_DIR = "checks"
FLOOR_CHECKS = ("onset", "spread", "change")
TOOLS = ("load-and-mix", "router", "measurement", "compare")
#: The events a run writes on the finding (ascender/report.py lists them).
FLOOR_EVENT = "floor-run"
CHECK_EVENT = "check-run"
#: How many saved days before the first flagged day are read as "before".
BEFORE_DAYS = 3
#: A value this share higher (or lower) than what it is compared with is off.
OFF = 0.25
#: The quantile read from a histogram when the goal names none.
DEFAULT_Q = 0.9
#: Work spread with a coefficient of variation under this is about even.
EVEN = 0.05
HOURS = 24
#: Per-server measures tried, in order, when the finding names none.
SERVER_MEASURES = ("vllm:inter_token_latency_seconds", "vllm:time_per_output_token_seconds",
                   "vllm:e2e_request_latency_seconds", "vllm:time_to_first_token_seconds")
REQUESTS = ("vllm:request_success_total",)
EPP_REQUESTS = ("llm_d_epp_request_total",)
PROMPT_TOKENS = "vllm:prompt_tokens_total"
OUTPUT_TOKENS = "vllm:generation_tokens_total"
CACHE_QUERIES = ("vllm:prefix_cache_queries_total", "vllm:gpu_prefix_cache_queries_total")
CACHE_HITS = ("vllm:prefix_cache_hits_total", "vllm:gpu_prefix_cache_hits_total")
RUNNING = "vllm:num_requests_running"
READY = "llm_d_epp_ready_endpoints"
STALE = "llm_d_epp_flow_control_stale_endpoints"
#: EPP-side metric names start like this; the rest are read on the servers.
EPP_PREFIXES = ("llm_d_epp", "inference_objective", "inference_pool", "inference_extension")
#: Events kept by the change check: every Warning, and these reasons.
EVENT_REASONS = ("Killing", "Evicted", "OOMKilling", "Preempted", "Preempting",
                 "NodeNotReady", "Rebooted", "Unhealthy", "BackOff", "FailedScheduling")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NUMBERED = re.compile(r"^(\d+)-")


class SurveyError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Which days, and whether the floor is due (stdlib only)
# --------------------------------------------------------------------------- #


def flag_days(case: Mapping[str, Any]) -> list[str]:
    """The days the finding's flags were seen, oldest first; with no flag
    (a typed question), its baseline day."""
    days = sorted({str(d) for s in case.get("signals") or [] for d in s.get("days") or []})
    if not days:
        base = (case.get("baseline") or {}).get("snapshot_id")
        days = [str(base)] if base else []
    return days


def _studies(case: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The finding's own studies (not a rung 3 results study)."""
    return [s for s in case.get("studies") or []
            if isinstance(s, Mapping) and s.get("role") != "sim2real" and s.get("path")]


def floor_path(ws: Path, case_id: str) -> Path:
    return Path(ws) / "cases" / case_id / FLOOR_FILE


def floor_due(ws: Path, case: Mapping[str, Any]) -> Optional[str]:
    """Why the floor must run now, or None. It is due at the plan stage,
    before the round's plan is recorded, while the finding has a study and
    its floor.json is missing, is from other flag days, or a study has no
    copy of it. Reads only."""
    if case.get("status", "open") != "open" or case.get("stage") != "plan":
        return None
    if (case.get("plan") or {}).get("sha256"):
        return None
    studies = _studies(case)
    if not studies:
        return None
    p = floor_path(ws, str(case["case_id"]))
    if not p.is_file():
        return "the floor's three checks (when, which servers, what changed) have not run yet"
    try:
        raw = p.read_bytes()
        doc = json.loads(raw)
    except (OSError, ValueError):
        return "the finding's floor.json can't be read: run the floor again"
    if not isinstance(doc, Mapping) or doc.get("flag_days") != flag_days(case):
        return "the finding has other flag days than when the floor ran"
    if not _same_place(doc.get("workspace"), ws):
        return ("the workspace has moved since the floor ran, so the files it cites are "
                "not where it says")
    for s in studies:
        copy = Path(ws) / str(s["path"]) / FLOOR_FILE
        try:
            same = copy.read_bytes() == raw
        except OSError:
            same = False
        if not same:
            return f"the study {s.get('slug') or s['path']} has no copy of the floor"
    return None


def _same_place(cited: Any, ws: Path) -> bool:
    """Is `cited` (the workspace a floor.json was made in) this workspace?
    A path the system can't use (one with a NUL character, from a damaged or
    hand-edited file) is not this workspace either."""
    if not cited:
        return False
    try:
        return Path(str(cited)).resolve() == Path(ws).resolve()
    except (OSError, ValueError):
        return False


def _day_before(day: str, n: int = 1) -> str:
    return (date.fromisoformat(day) - timedelta(days=n)).isoformat()


def saved_days(ws: Path) -> list[str]:
    """Days with a saved snapshot, oldest first: those with snapshot.json,
    which the recorder writes last (the change check's own list)."""
    from ascender.changes import run as changes_run
    return [d for d in changes_run.snapshot_days(ws) if _DAY.match(d)]


# --------------------------------------------------------------------------- #
# The finding's context: its pool, its days, and their readers
# --------------------------------------------------------------------------- #


@dataclass
class Look:
    """What a check reads: one saved metric, how, and why it was chosen."""
    metric: str
    folder: str
    kind: str                       # histogram | counter | gauge
    chosen: str
    q: float = DEFAULT_Q
    role: Optional[str] = None
    side: str = "servers"           # servers | router
    match: tuple = ()

    def words(self) -> str:
        what = {"histogram": f"p{_pct(self.q)}", "counter": "increase per hour",
                "gauge": "mean"}[self.kind]
        return f"{self.metric} ({what}" + (f", role {self.role}" if self.role else "") + ")"

    def out(self) -> dict[str, Any]:
        return {"metric": self.metric, "folder": self.folder, "kind": self.kind,
                "quantile": self.q if self.kind == "histogram" else None, "role": self.role,
                "side": self.side, "chosen": self.chosen}


def _pct(q: float) -> str:
    return f"{q * 100:g}"


class Context:
    """One finding's pool and days, with cached readers."""

    def __init__(self, ws: Path, case: Mapping[str, Any]) -> None:
        from detectors.core import scope
        # Absolute, so every fact cites a path the answer validator finds
        # from the study (it reads a relative path from the study's root).
        self.ws = Path(ws).resolve()
        self.case = case
        self.case_id = str(case["case_id"])
        self.pool_id = str(case["pool_id"])
        cpath = self.ws / "cluster.yaml"
        if not cpath.is_file():
            raise SurveyError(f"no cluster.yaml in {self.ws}")
        try:
            self.cluster = scope.load_cluster(cpath)
        except scope.ScopeError as exc:
            raise SurveyError(f"cluster.yaml can't be read: {exc}") from None
        try:
            self.pool = self.cluster.pool(self.pool_id)
        except (KeyError, ValueError, LookupError) as exc:
            raise SurveyError(f"cluster.yaml has no pool {self.pool_id!r}: {exc}") from None
        self.namespace = self.pool.namespace
        self.role_label = self.pool.role_label
        saved = saved_days(self.ws)
        self.flag_days = flag_days(case)
        self.days = [d for d in self.flag_days if d in saved]
        self.not_saved = [d for d in self.flag_days if d not in saved]
        first = self.flag_days[0] if self.flag_days else None
        self.before = [d for d in saved if first and d < first][-BEFORE_DAYS:]
        self.saved = saved
        self._views: dict[str, Any] = {}
        self._series: dict[str, Any] = {}
        self._cells: dict[tuple, tuple] = {}
        self._missing: dict[tuple, list] = {}
        self._kubes: dict[str, Any] = {}

    def snap(self, day: str) -> Path:
        return self.ws / "snapshots" / day

    def view(self, day: str) -> Any:
        if day not in self._views:
            from ascender import goals
            self._views[day] = goals.pool_views(self.ws, day, self.cluster).get(self.pool_id)
        return self._views[day]

    def series(self, day: str) -> Any:
        if day not in self._series:
            from ascender import windows as wr
            self._series[day] = wr.Series(self.snap(day))
        return self._series[day]

    def has(self, day: str, folder: str) -> bool:
        return (self.snap(day) / "series" / folder).is_dir()

    def abs(self, rel: str) -> str:
        return str(self.ws / rel)

    # -- reading a look, per group and hour -------------------------------- #

    def keep(self, look: Look, day: str) -> tuple[Optional[Callable], Optional[str]]:
        from ascender import goals
        view = self.view(day)
        if view is None:
            return None, "the pool is not in cluster.yaml's pool list for this day"
        if look.side == "router":
            if not (view.epps or view.epp_match):
                return None, f"no router in use for the pool that day ({view.epp_why})"
            m = goals.Measure("epp_histogram", look.metric, match=look.match)
            return goals.epp_keep(view, m), None
        if view.shared_namespace and not view.server_label:
            return None, ("the pool shares its namespace and the day names no server label "
                          "for it, so its servers can't be told apart")
        return goals.server_keep(view, None), None

    def cells(self, look: Look, day: str, by: Sequence[str]
              ) -> tuple[dict[tuple, list], Optional[str]]:
        """group -> 24 hourly cells (None where not known), or ({}, why)."""
        key = (look.folder, look.kind, look.side, look.match, day, tuple(by))
        if key not in self._cells:
            self._cells[key] = self._read(look, day, tuple(by))
        return self._cells[key]

    def _read(self, look: Look, day: str, by: tuple) -> tuple[dict[tuple, list], Optional[str]]:
        from ascender import steps as st
        from ascender import windows as wr
        keep, why = self.keep(look, day)
        if keep is None:
            return {}, why
        series = self.series(day)
        try:
            if look.kind == "histogram":
                t = wr.bucket_table(series, look.folder, day, "1h", by=by, keep=keep)
            elif look.kind == "counter":
                t = wr.counter_table(series, look.folder, day, "1h", by=by, keep=keep)
            else:
                g = st.gauge_steps(series, look.folder, day, by=by, keep=keep, how="mean")
                if not g.known:
                    return {}, g.why
                per = st.STEPS // HOURS
                out: dict[tuple, list] = {}
                for grp, row in g.groups.items():
                    hours = []
                    for h in range(HOURS):
                        vals = [v for v in row[h * per:(h + 1) * per] if v is not None]
                        hours.append((sum(vals), len(vals)) if vals else None)
                    out[grp] = hours
                return out, None
        except (OSError, ValueError) as exc:
            return {}, f"the saved series could not be read: {exc}"
        if not t.known:
            return {}, t.why
        return {g: [r.value if r.known else None for r in rs] for g, rs in t.groups.items()}, None

    def role_of(self, pod: str, label_value: str) -> str:
        from ascender import stalls
        return stalls._role_of({"pod": pod, self.role_label: label_value}, self.role_label)[0]

    def server_cells(self, look: Look, day: str) -> tuple[dict[tuple[str, str], list],
                                                          Optional[str]]:
        """(pod, role) -> 24 hourly cells, for the look's servers (its role
        only, when it names one)."""
        cells, why = self.cells(look, day, ("pod", self.role_label))
        out = {}
        for (pod, lab), row in cells.items():
            if not pod:
                continue
            role = self.role_of(pod, lab)
            if look.role and role != look.role:
                continue
            out[(pod, role)] = row
        if cells and not out and why is None:
            why = f"no server of role {look.role} in the saved series"
        return out, why

    def missing(self, look: Look, day: str) -> list[list[str]]:
        """For each hour of the day, the look's servers that should have a
        reading then but have none. A server listed as running in the
        day's pods.json should have one from when it started (whether it
        was read that day, or only on the other days read); a server read
        that day but not listed, between its first and last reading. A
        router look has no servers: every hour is []."""
        key = (look.folder, look.kind, look.side, look.match, look.role, day)
        if key in self._missing:
            return self._missing[key]
        out: list[list[str]] = [[] for _ in range(HOURS)]
        if look.side == "servers":
            cells, _why = self.server_cells(look, day)
            rows = {pod: row for (pod, _role), row in cells.items()}
            others: set[str] = set()
            for x in self.before + self.days:
                if x != day:
                    others |= {pod for pod, _role in self.server_cells(look, x)[0]}
            listed = _running(_kube(self, day).pods, day)
            for pod in sorted(set(rows) | (others & set(listed))):
                row = rows.get(pod) or [None] * HOURS
                read = [h for h, c in enumerate(row) if c is not None]
                if pod in listed:
                    lo, hi = min([listed[pod]] + read[:1]), HOURS
                elif read:
                    lo, hi = read[0], read[-1] + 1
                else:
                    continue
                for h in range(lo, hi):
                    if row[h] is None:
                        out[h].append(pod)
        self._missing[key] = out
        return out


# --------------------------------------------------------------------------- #
# Numbers from cells
# --------------------------------------------------------------------------- #


def _r(x: Optional[float]) -> Optional[float]:
    """Rounded to 4 significant figures (None stays None)."""
    if x is None:
        return None
    return float(f"{x:.4g}")


def merge(kind: str, parts: Iterable[Any]) -> Any:
    """Cells of one hour (several servers) as one cell."""
    from ascender import windows as wr
    parts = [p for p in parts if p is not None]
    if not parts:
        return None
    if kind == "histogram":
        return wr.add_buckets(parts)[0]
    if kind == "counter":
        return sum(parts)
    return (sum(p[0] for p in parts), sum(p[1] for p in parts))


def value(look: Look, cells: Iterable[Any]) -> Optional[float]:
    """The look's number over these cells: a quantile of the buckets added
    up, the mean increase per cell, or the mean of a gauge."""
    from ascender import windows as wr
    cells = [c for c in cells if c is not None]
    if not cells:
        return None
    if look.kind == "histogram":
        return wr.quantile(wr.add_buckets(cells)[0], look.q)
    if look.kind == "counter":
        return sum(cells) / len(cells)
    n = sum(c[1] for c in cells)
    return sum(c[0] for c in cells) / n if n else None


def total(kind: str, cells: Iterable[Any]) -> Optional[float]:
    """A counter's increase over these cells (a histogram's request count)."""
    from ascender import windows as wr
    cells = [c for c in cells if c is not None]
    if not cells:
        return None
    if kind == "histogram":
        return wr.requests(wr.add_buckets(cells)[0])
    if kind == "counter":
        return float(sum(cells))
    return None


def ratio(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or b == 0:
        return None
    return a / b


def off(r: Optional[float]) -> Optional[str]:
    """'higher' or 'lower' when a ratio is off, else None."""
    if r is None:
        return None
    if r >= 1 + OFF:
        return "higher"
    if r <= 1 / (1 + OFF):
        return "lower"
    return None


def _median(xs: Iterable[Optional[float]]) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _running(pods: Optional[Mapping[str, Any]], day: str) -> dict[str, int]:
    """pod -> the hour of `day` it started (0: before the day), for the pods
    pods.json lists as running ({} with no pods.json). A pod that started
    after the day is left out."""
    from ascender import stalls
    from ascender import windows as wr
    out = {}
    for name, obj in (pods or {}).items():
        status = (obj.get("status") or {}) if isinstance(obj, Mapping) else {}
        if status.get("phase") not in (None, "Running"):
            continue
        t = stalls._ts(status.get("startTime"))
        h = 0 if t is None else int((t - wr.day_start(day)) // 3600)
        if h < HOURS:
            out[name] = max(h, 0)
    return out


def pool_hours(ctx: Context, look: Look, day: str) -> tuple[list, Optional[str]]:
    """24 pool-wide cells of one day. A counter's hour is the sum over the
    servers, so an hour a server was not read (Context.missing) is not
    known: the sum of the others is not the pool's."""
    if look.side == "router":
        cells, why = ctx.cells(look, day, ())
        return (cells.get((), [None] * HOURS) if cells else [None] * HOURS), why
    cells, why = ctx.server_cells(look, day)
    row = [merge(look.kind, [r[h] for r in cells.values()]) for h in range(HOURS)]
    if look.kind == "counter" and cells:
        gaps = ctx.missing(look, day)
        row = [None if gaps[h] else c for h, c in enumerate(row)]
    return row, why


def gap_why(ctx: Context, look: Look, day: str, row: Sequence[Any]) -> Optional[str]:
    """Why the day is not wholly read: the hours with no pool reading, and
    the servers with no reading in some hours. None when every hour of
    every server was read."""
    gaps = ctx.missing(look, day)
    hours = [h for h in range(HOURS) if row[h] is None or gaps[h]]
    if not hours:
        return None
    pods = sorted({p for g in gaps for p in g})
    why = f"{len(hours)} of {HOURS} hours not read"
    if pods:
        why += f" on every server (no reading from {', '.join(pods)} in some hours)"
    return why


# --------------------------------------------------------------------------- #
# Choosing the look
# --------------------------------------------------------------------------- #


def _folder(metric: str) -> str:
    from ascender import steps as st
    m = metric[:-len("_bucket")] if metric.endswith("_bucket") else metric
    return st.folder(m)


def _kind(ctx: Context, folder: str, days: Iterable[str]) -> Optional[str]:
    days = list(days)
    if any(ctx.has(d, folder + "_bucket") for d in days):
        return "histogram"
    if any(ctx.has(d, folder) for d in days):
        return "counter" if folder.endswith(("_total", "_count", "_sum")) else "gauge"
    return None


def look_for(ctx: Context, metric: str, chosen: str, *, q: Optional[float] = None,
             role: Optional[str] = None, side: Optional[str] = None,
             match: tuple = ()) -> Optional[Look]:
    """A look at `metric`, or None when no day read holds it."""
    folder = _folder(metric)
    kind = _kind(ctx, folder, ctx.days + ctx.before)
    if kind is None:
        return None
    if side is None:
        side = "router" if folder.startswith(EPP_PREFIXES) else "servers"
    return Look(metric=metric, folder=folder, kind=kind, chosen=chosen,
                q=q if q is not None else DEFAULT_Q, role=role, side=side, match=match)


def _goal(ws: Path, pool_id: str, goal_id: Optional[str]) -> Optional[Mapping[str, Any]]:
    if not goal_id:
        return None
    from ascender import goals
    doc, _sha = goals.objective_doc(ws)
    for g in ((((doc or {}).get("pools") or {}).get(pool_id) or {}).get("goals") or []):
        if isinstance(g, Mapping) and str(g.get("id")) == str(goal_id):
            return g
    return None


def _has_role(ctx: Context, look: Look) -> bool:
    for day in ctx.days + ctx.before:
        cells, _why = ctx.cells(look, day, ("pod", ctx.role_label))
        if any(pod and ctx.role_of(pod, lab) == look.role for pod, lab in cells):
            return True
    return False


def choose_looks(ctx: Context, metric: Optional[str] = None
                 ) -> tuple[Optional[Look], Optional[Look], list[str]]:
    """(the look for when it started, the per-server look, notes). Asked:
    `metric`. Else the finding's goal's measure, a peer-group flag's
    metric, then the first saved per-server latency (SERVER_MEASURES)."""
    from ascender import goals
    notes: list[str] = []
    found: Optional[Look] = None
    if metric:
        found = look_for(ctx, metric, "asked for")
        if found is None:
            raise SurveyError(f"{metric} is not saved on the days read "
                              f"({', '.join(ctx.before + ctx.days) or 'none'}); check the "
                              "name, or leave out --metric to read the finding's own measure")
    if found is None:
        g = _goal(ctx.ws, ctx.pool_id, (ctx.case.get("goal") or {}).get("goal_id"))
        if g is not None:
            m, why = goals.parse_measure(g)
            if m is None:
                notes.append(f"the goal {g.get('id')}: {why}")
            elif m.kind in ("histogram", "epp_histogram"):
                found = look_for(ctx, m.a, f"the finding's goal {g.get('id')}", q=m.quantile,
                                 role=m.role, match=m.match,
                                 side="router" if m.kind == "epp_histogram" else "servers")
                if found is None:
                    notes.append(f"the goal's metric {m.a} is not saved on the days read")
            else:
                notes.append(f"the goal {g.get('id')} is a {m.kind.replace('_', ' ')}, not a "
                             "series read per hour")
    if found is None:
        for s in ctx.case.get("signals") or []:
            mm = (s.get("key") or {}).get("metric")
            if mm and str(mm) != "None":
                found = look_for(ctx, str(mm), "the finding's peer-group flag")
                if found is not None:
                    break
    for lk in (found,):
        if lk is not None and lk.role and lk.side == "servers" and not _has_role(ctx, lk):
            notes.append(f"no server has role {lk.role} in the saved series, so every "
                         "server is read")
            lk.role = None
    server = found if found is not None and found.side == "servers" else None
    if server is None:
        for mm in SERVER_MEASURES:
            server = look_for(ctx, mm, "the first saved per-server latency")
            if server is not None:
                break
    if found is None:
        found = server
    if found is None:
        notes.append("none of the finding's measures, nor a per-server latency ("
                     + ", ".join(SERVER_MEASURES) + "), is saved on the days read")
    return found, server, notes


# --------------------------------------------------------------------------- #
# Facts, and checking what they cite
# --------------------------------------------------------------------------- #


SELF = "<self>"


class Section:
    """One check's part of a file: its data, facts and what it could not read."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.data: dict[str, Any] = {}
        self.facts: list[dict[str, Any]] = []
        self.not_known: list[dict[str, str]] = []

    def fact(self, what: str, val: Any, file: str = SELF, field: Optional[str] = None,
             *, at: Optional[str] = None) -> None:
        """A fact. With no file, it cites this check's own file at
        `<section>.data.<at>` (or `field`)."""
        if isinstance(val, bool):
            val = "yes" if val else "no"
        if val is None or (isinstance(val, str) and not val.strip()):
            return
        if file == SELF:
            field = field or f"{self.name}.data.{at}"
        self.facts.append({"what": what, "value": val, "file": file, "field": field or ""})

    def unknown(self, what: str, why: Optional[str]) -> None:
        self.not_known.append({"what": what, "why": str(why or "not known")})

    def out(self) -> dict[str, Any]:
        return {"data": self.data, "facts": self.facts, "not_known": self.not_known}


def _at(doc: Any, field: str) -> Any:
    """The value at a field: keys joined by dots; `name[key=value]` picks the
    list item whose key holds value. A key or a value may hold dots itself
    (a pod, node or sender name): the keys the document has are matched, so
    `after.team.a` finds the key `team.a`. KeyError when there is none."""
    cur: Any = doc
    rest = field
    while True:
        if not rest.startswith("["):
            if not isinstance(cur, Mapping):
                raise KeyError(rest)
            keys = sorted((k for k in cur if isinstance(k, str) and rest.startswith(k)
                           and rest[len(k):len(k) + 1] in ("", ".", "[")), key=len,
                          reverse=True)
            for k in keys:
                tail = rest[len(k):]
                if not tail:
                    return cur[k]
                try:
                    return _at(cur[k], tail[1:] if tail[0] == "." else tail)
                except KeyError:
                    continue
            raise KeyError(rest)
        end = rest.find("]")
        k, eq, v = rest[1:end].partition("=")
        if end < 0 or not eq or not isinstance(cur, list):
            raise KeyError(rest)
        hit = [x for x in cur if isinstance(x, Mapping) and str(_dig(x, k)) == v]
        if not hit:
            raise KeyError(rest)
        cur, rest = hit[0], rest[end + 1:]
        if not rest:
            return cur
        if rest[0] == ".":
            rest = rest[1:]


def _dig(item: Mapping[str, Any], key: str) -> Any:
    """item[key], or a dotted key inside it (`metadata.name`)."""
    if key in item:
        return item[key]
    try:
        return _at(item, key)
    except KeyError:
        return None


def _check_facts(doc: dict[str, Any], own: str, root: Path) -> None:
    """Point each fact at its file, and keep only facts whose file holds the
    value (and, for a snapshot file, matches its snapshot.json). Changes
    `doc`."""
    from ascender.investigation import validate_answer as va
    bad: list[dict[str, Any]] = []
    problems: dict[str, Optional[str]] = {}
    for name in [k for k, v in doc.items() if isinstance(v, Mapping) and "facts" in v]:
        sec = doc[name]
        kept = []
        for f in sec["facts"]:
            if f["file"] == SELF:
                f["file"] = own
                try:
                    ok = va.scalar_matches(_at(doc, f["field"]), f["value"])
                    why = None if ok else "the value is not at that field"
                except KeyError:
                    why = "the field is not in the file"
            else:
                path = Path(f["file"])
                if f["file"] not in problems:
                    if not path.is_file():
                        problems[f["file"]] = "the file is not there"
                    else:
                        problems[f["file"]] = va.snapshot_problem(path, root)
                why = problems[f["file"]]
                if why is None:
                    found, err = va.file_contains(path, f["value"])
                    why = err or (None if found else "the file does not hold the value")
            if why is None:
                kept.append(f)
            else:
                bad.append(dict(f, section=name, why=why))
        sec["facts"] = kept
    doc["not_cited"] = bad


def _write_json(path: Path, doc: Mapping[str, Any]) -> bytes:
    from detectors.core import files
    path.parent.mkdir(parents=True, exist_ok=True)
    files.atomic_write_json(path, doc, indent=1, sort_keys=True)
    return path.read_bytes()


def _event(ws: Path, case: Mapping[str, Any], kind: str, *, by: str, key: Any,
           detail: Mapping[str, Any]) -> None:
    from ascender import ledger
    from ascender.cases import store
    ev = ledger.make(kind, who=by, source="agent", cluster_id=case["cluster_id"],
                     pool_id=case["pool_id"], case_id=case["case_id"], key=key,
                     detail=detail)
    store.LocalWorkQueue(ws).add_events(case["case_id"], [ev])


def _head(ctx: Context, schema: str) -> dict[str, Any]:
    return {"schema": schema, "case_id": ctx.case_id, "pool_id": ctx.pool_id,
            "workspace": str(ctx.ws), "namespace": ctx.namespace,
            "flag_days": ctx.flag_days, "days": ctx.days, "days_not_saved": ctx.not_saved,
            "before_days": ctx.before}


# --------------------------------------------------------------------------- #
# The floor: onset
# --------------------------------------------------------------------------- #


def _hhmm(h: int) -> str:
    return f"{h:02d}:00"


def check_onset(ctx: Context, look: Optional[Look]) -> Section:
    sec = Section("onset")
    d = sec.data
    flags = []
    for s in ctx.case.get("signals") or []:
        flags.append({"what": s.get("what") or s.get("key_text") or s.get("fingerprint"),
                      "source": s.get("source"), "first_seen": s.get("first_seen"),
                      "last_seen": s.get("last_seen"), "days": len(s.get("days") or [])})
    d["flags"] = flags
    d["first_flag_day"] = ctx.flag_days[0] if ctx.flag_days else None
    d["last_flag_day"] = ctx.flag_days[-1] if ctx.flag_days else None
    d["flag_days_count"] = len(ctx.flag_days)
    sec.fact("the first day a flag of the finding was seen", d["first_flag_day"],
             at="first_flag_day")
    sec.fact("the last day a flag of the finding was seen", d["last_flag_day"],
             at="last_flag_day")
    sec.fact("days with a flag", d["flag_days_count"], at="flag_days_count")
    if ctx.not_saved:
        sec.unknown("flag days not saved", ", ".join(ctx.not_saved)
                    + ": no snapshot for these days")
    _slo_windows(ctx, sec)
    if look is None:
        sec.unknown("the measure hour by hour", "no measure to read (see measure_notes)")
        return sec
    d["measure"] = look.out()
    before_rows = []
    for day in ctx.before:
        row, why = pool_hours(ctx, look, day)
        _onset_unknown(ctx, sec, look, day, row, why)
        before_rows.append([value(look, [c]) for c in row])
    before = [_r(_median(r[h] for r in before_rows)) for h in range(HOURS)]
    d["hours_before"] = before if ctx.before else None
    d["hours"], d["hours_ratio"] = {}, {}
    d["hours_higher"], d["hours_lower"], d["hours_off"], d["hours_off_count"] = {}, {}, {}, {}
    d["hours_higher_count"], d["hours_lower_count"], d["hours_read_count"] = {}, {}, {}
    d["day_value"], d["day_ratio"] = {}, {}
    before_cells = []
    for day in ctx.before:
        before_cells += pool_hours(ctx, look, day)[0]
    d["day_value"]["before"] = _r(value(look, before_cells)) if ctx.before else None
    rows = {}
    for day in ctx.days:
        row, why = pool_hours(ctx, look, day)
        _onset_unknown(ctx, sec, look, day, row, why)
        rows[day] = row
    flagged = [c for day in ctx.days for c in rows[day]]
    d["way"], d["way_why"] = _way(look, ratio(value(look, flagged), d["day_value"]["before"]))
    first_off = None
    for day in ctx.days:
        row = rows[day]
        vals = [_r(value(look, [c])) for c in row]
        d["hours"][day] = vals
        if ctx.before:
            rs = [_r(ratio(v, b)) for v, b in zip(vals, before)]
            d["hours_ratio"][day] = rs
            d["hours_higher"][day] = [_hhmm(h) for h, r in enumerate(rs) if off(r) == "higher"]
            d["hours_lower"][day] = [_hhmm(h) for h, r in enumerate(rs) if off(r) == "lower"]
            # An hour with no value that day or before is not read: it is
            # neither off nor fine. With no hour read, there is no count.
            read = sum(r is not None for r in rs)
            d["hours_read_count"][day] = read
            for way in ("higher", "lower"):
                d[f"hours_{way}_count"][day] = len(d[f"hours_{way}"][day]) if read else None
            hours_off = d[f"hours_{d['way']}"][day]
            d["hours_off"][day] = hours_off
            d["hours_off_count"][day] = len(hours_off) if read else None
            if not read:
                sec.unknown(f"hours on {day} against the same hour before",
                            f"no hour of {look.metric} read on both {day} and the days before")
            if hours_off and first_off is None:
                first_off = {"day": day, "hour": hours_off[0], "way": d["way"]}
        d["day_value"][day] = _r(value(look, row))
        d["day_ratio"][day] = _r(ratio(d["day_value"][day], d["day_value"]["before"]))
    d["first_hour_off"] = first_off
    if not ctx.before:
        sec.unknown("hours against the days before", "no saved day before the first flag day")
    for day in ctx.days:
        sec.fact(f"{look.words()} on {day}", d["day_value"].get(day), at=f"day_value.{day}")
        sec.fact(f"{look.words()} on {day}, against the days before (times)",
                 d["day_ratio"].get(day), at=f"day_ratio.{day}")
        if day in d["hours_off_count"]:
            sec.fact(f"hours on {day} with {look.metric} read, that day and the same hour "
                     "before (of 24)", d["hours_read_count"][day], at=f"hours_read_count.{day}")
            for way in ("higher", "lower"):
                sec.fact(f"hours on {day} with {look.metric} a quarter or more {way} than the "
                         "same hour before", d[f"hours_{way}_count"][day],
                         at=f"hours_{way}_count.{day}")
    sec.fact(f"{look.words()} on the days before", d["day_value"]["before"],
             at="day_value.before")
    if first_off:
        sec.fact(f"the first hour {look.metric} was a quarter or more {first_off['way']} than "
                 f"the same hour before ({first_off['day']}, UTC)", first_off["hour"],
                 at="first_hour_off.hour")
        sec.fact("the day of that first hour", first_off["day"], at="first_hour_off.day")
    return sec


def _onset_unknown(ctx: Context, sec: Section, look: Look, day: str, row: list,
                   why: Optional[str]) -> None:
    """What of the measure was not read that day. A counter is summed over
    the servers, so its hours with a server not read are named too."""
    if why:
        sec.unknown(f"{look.metric} on {day}", why)
    elif look.kind == "counter" and look.side == "servers":
        gap = gap_why(ctx, look, day, row)
        if gap and any(ctx.missing(look, day)):
            sec.unknown(f"{look.metric} summed over the servers on {day}", gap)


def _way(look: Look, r: Optional[float]) -> tuple[str, str]:
    """Which way the measure went wrong on the flag days, and why we say so:
    the way all the flag days together moved against the days before, else
    higher (a latency or a quantile is worse higher)."""
    if r is not None and r != 1:
        return ("higher" if r > 1 else "lower"), ("the way the flag days moved against the "
                                                  "days before")
    return "higher", ("the flag days did not move against the days before (or can't be "
                      "compared): higher, as for a latency")


def goal_row(ctx: Context, day: str, gid: str
             ) -> tuple[Optional[Mapping[str, Any]], Path, Optional[str]]:
    """(the goal's row in the day's verdict/goals.json, that file, why not).
    The goal `waste` is in verdict/waste.json (ascender/waste.py)."""
    from ascender import goals, waste
    p = goals.path_for(ctx.ws, day)
    try:
        doc = goals.read(ctx.ws, day)
    except (OSError, ValueError) as exc:
        return None, p, f"goals.json can't be read: {exc}"
    for g in ((((doc or {}).get("pools") or {}).get(ctx.pool_id) or {}).get("goals") or []):
        if isinstance(g, Mapping) and str(g.get("id")) == str(gid):
            return g, p, None
    if str(gid) == waste.GOAL_ID:
        return waste.row(ctx.ws, day, ctx.pool_id)
    if doc is None:
        return None, p, "the day has no goals.json"
    return None, p, f"goals.json has no row for goal {gid}"


def _slo_windows(ctx: Context, sec: Section) -> None:
    """The finding's goal's windows missed each flagged day (goals.json)."""
    gid = (ctx.case.get("goal") or {}).get("goal_id")
    sec.data["slo"] = {}
    if not gid:
        sec.unknown("the goal's windows", "the finding names no goal")
        return
    for day in ctx.days:
        row, p, why = goal_row(ctx, day, gid)
        tiers = ((row.get("slo") or {}).get("tiers") or {}) if row else {}
        if not tiers:
            sec.unknown(f"the goal's windows on {day}",
                        why or (f"goal {gid} has no SLO windows: it has no target"
                                if row and row.get("result") == "measured"
                                else f"goals.json has no SLO windows for goal {gid}"))
            continue
        out = {}
        for tier, t in sorted(tiers.items()):
            missed = [w.get("start") for w in t.get("windows") or []
                      if isinstance(w, Mapping) and w.get("result") == "missed"]
            out[tier] = {"missed": t.get("windows_missed"), "first_missed": missed[0]
                         if missed else None, "missed_starts": missed}
            at = f"pools.{ctx.pool_id}.goals[id={gid}].slo.tiers.{tier}"
            sec.fact(f"windows of goal {gid} missed on {day} ({_tier(tier)})",
                     t.get("windows_missed"), str(p), f"{at}.windows_missed")
            if missed:
                sec.fact(f"the first window of goal {gid} missed on {day} ({_tier(tier)}, "
                         "UTC)", missed[0], str(p), f"{at}.windows[start={missed[0]}].start")
        sec.data["slo"][day] = out


def _tier(tier: str) -> str:
    return "the whole pool" if tier == "all" else f"tier {tier}"


# --------------------------------------------------------------------------- #
# The floor: spread
# --------------------------------------------------------------------------- #


def _kube(ctx: Context, day: str) -> Any:
    from ascender import stalls
    if day not in ctx._kubes:
        ctx._kubes[day] = stalls.read_kube(ctx.ws, day, ctx.pool_id, ctx.namespace)
    return ctx._kubes[day]


def _pods_rel(day: str, ns: str) -> str:
    return f"snapshots/{day}/cluster-config/{ns}/pods.json"


def check_spread(ctx: Context, look: Optional[Look]) -> Section:
    from ascender import stalls
    sec = Section("spread")
    d = sec.data
    if look is None:
        sec.unknown("each server's measure", "no per-server measure is saved on the days read")
        return sec
    d["measure"] = look.out()
    now: dict[tuple[str, str], list] = {}
    for day in ctx.days:
        cells, why = ctx.server_cells(look, day)
        if why:
            sec.unknown(f"{look.metric} per server on {day}", why)
        for k, row in cells.items():
            now.setdefault(k, []).extend(row)
    before: dict[tuple[str, str], list] = {}
    for day in ctx.before:
        cells, why = ctx.server_cells(look, day)
        if why:
            sec.unknown(f"{look.metric} per server on {day}", why)
        for k, row in cells.items():
            before.setdefault(k, []).extend(row)
    vals = {k: value(look, row) for k, row in now.items()}
    vals = {k: v for k, v in vals.items() if v is not None}
    # A server read on the days before and still running (or with no
    # pods.json to tell) but not read on the flag days is not left out
    # unsaid: "every server" would then be every server read.
    kubes = {day: _kube(ctx, day) for day in ctx.days}
    listed = {p for day, k in kubes.items() for p in _running(k.pods, day)}
    told = any(k.pods is not None for k in kubes.values())
    read_now = {p for p, _r_ in vals}
    unread = sorted({p for (p, _r_), row in before.items() if value(look, row) is not None
                     and p not in read_now and (p in listed or not told)})
    d["not_read"] = unread
    for pod in unread:
        sec.unknown(f"{look.metric} on server {pod}",
                    "read on the days before but not on the flag days, though "
                    + ("pods.json lists it as running" if told else
                       "whether it still ran is not known (no pods.json)"))
    roles = sorted({r for _p, r in vals})
    before_by_role = {r: _median(value(look, row) for (_p, rr), row in before.items()
                                 if rr == r) for r in roles}
    peers_by_role = {r: _median(v for (_p, rr), v in vals.items() if rr == r) for r in roles}
    nodes: dict[str, Optional[str]] = {}
    node_day: dict[str, str] = {}
    for day in reversed(ctx.days):
        k = _kube(ctx, day)
        for (pod, _r_) in vals:
            obj = (k.pods or {}).get(pod)
            if pod not in nodes and obj is not None:
                nodes[pod] = stalls.pod_entry(obj).get("node")
                node_day[pod] = day
    servers = []
    for (pod, role), v in sorted(vals.items()):
        vb = ratio(v, before_by_role.get(role))
        vp = ratio(v, peers_by_role.get(role))
        servers.append({"pod": pod, "role": role, "node": nodes.get(pod), "value": _r(v),
                        "vs_before": _r(vb), "vs_peers": _r(vp),
                        "off": off(vb) if vb is not None else off(vp),
                        "against": "before" if vb is not None else "peers"})
    d["servers"] = servers
    d["before_by_role"] = {r: _r(v) for r, v in before_by_role.items()}
    d["peers_by_role"] = {r: _r(v) for r, v in peers_by_role.items()}
    n = len(servers)
    offs = [s for s in servers if s["off"]]
    d["read"], d["off"] = n, len(offs)
    d["off_share"] = _r(len(offs) / n) if n else None
    if n == 0:
        d["scope"] = None
        sec.unknown("which servers", "no server's measure could be read on the flag days")
        return sec
    if n == 1 and offs:
        d["scope"] = "the only server"
    elif n == 1:
        d["scope"] = "the only server, not off" if servers[0]["against"] == "before" \
            else "one server only: nothing to compare it with"
    elif not offs:
        d["scope"] = "no server"
    elif len(offs) == n:
        d["scope"] = "every server"
    else:
        d["scope"] = "some servers"
    if unread:
        m = len(unread)
        d["scope"] += (f" (of the {n} read; {m} more known server{'s' if m != 1 else ''} "
                       "not read)")
    d["by_role"] = {r: {"read": sum(s["role"] == r for s in servers),
                        "off": sum(s["role"] == r and bool(s["off"]) for s in servers)}
                    for r in roles}
    off_nodes = sorted({s["node"] for s in offs if s["node"]})
    ok_nodes = sorted({s["node"] for s in servers if not s["off"] and s["node"]})
    d["off_nodes"] = off_nodes
    d["nodes_known"] = "yes" if all(s["node"] for s in servers) else "no"
    # A count over the nodes known is not a count of nodes: with a node not
    # known (or a server not read), the count is not known.
    d["off_nodes_count"] = len(off_nodes) if all(s["node"] for s in offs) else None
    d["off_only_nodes"] = [x for x in off_nodes if x not in ok_nodes]
    d["off_only_nodes_count"] = (len(d["off_only_nodes"])
                                 if d["nodes_known"] == "yes" and not unread else None)
    sec.fact("servers read on the flag days", n, at="read")
    sec.fact(f"servers with {look.metric} off", len(offs), at="off")
    sec.fact("the share of servers that are off", d["off_share"], at="off_share")
    sec.fact("which servers are off", d["scope"], at="scope")
    for r in roles:
        sec.fact(f"{r} servers off", d["by_role"][r]["off"], at=f"by_role.{r}.off")
        sec.fact(f"{r} servers read", d["by_role"][r]["read"], at=f"by_role.{r}.read")
    for s in servers:
        against = "the same role before" if s["against"] == "before" else "its peers"
        key = "vs_before" if s["against"] == "before" else "vs_peers"
        sec.fact(f"{look.words()} on server {s['pod']}, against {against} (times)", s[key],
                 field=f"spread.data.servers[pod={s['pod']}].{key}")
    if offs:
        sec.fact("nodes the off servers run on", d["off_nodes_count"], at="off_nodes_count")
        sec.fact("nodes that hold only off servers", d["off_only_nodes_count"],
                 at="off_only_nodes_count")
        for s in offs:
            if s["node"]:
                day = node_day[s["pod"]]
                sec.fact(f"the node of off server {s['pod']} ({day})", s["node"],
                         ctx.abs(_pods_rel(day, ctx.namespace)),
                         f"items[metadata.name={s['pod']}].spec.nodeName")
    if d["nodes_known"] == "no":
        sec.unknown("the node of every server", "pods.json does not list every server read "
                    "(or was not saved)")
    if offs and d["off_only_nodes_count"] is None:
        sec.unknown("nodes that hold only off servers", "the node of every server read is not "
                    "known, or a known server was not read on the flag days")
    return sec


# --------------------------------------------------------------------------- #
# The floor: change
# --------------------------------------------------------------------------- #


def _pool_pods(ctx: Context, look: Optional[Look], day: str, k: Any
               ) -> tuple[set[str], Optional[str]]:
    """(the pool's pods that day, why they are not known). With its
    namespace alone and no server_label: every pod in pods.json, and the
    servers in its own series. Sharing it, or with a server_label (the
    namespace may hold an InferencePool the owner did not pick): only the
    servers in its own series (every role, not only the look's), so when
    that series can't be read the pods are not known, never "none"."""
    pods: set[str] = set()
    why: Optional[str] = None
    if look is not None:
        cells, why = ctx.cells(look, day, ("pod", ctx.role_label))
        pods |= {p for p, _lab in cells if p}
        if why is None and not pods:
            why = f"no server in the saved {look.metric} series"
    else:
        why = "no per-server series to tell the pool's servers apart"
    if not ctx.cluster.narrows_by_label(ctx.pool_id):
        return pods | set((k.pods or {}).keys()), None
    return pods, why


def _in(t: Optional[float], start: float, end: float) -> bool:
    return t is not None and start <= t < end


def check_change(ctx: Context, look: Optional[Look]) -> Section:
    from ascender import stalls
    from ascender import windows as wr
    sec = Section("change")
    d = sec.data
    if not ctx.flag_days:
        sec.unknown("changes near the start", "the finding has no flag day")
        return sec
    first = ctx.flag_days[0]
    lo, hi = _day_before(first), _day_before(first, -1)
    start, end = wr.day_start(lo), wr.day_start(hi) + wr.DAY_S
    days = [x for x in ctx.saved if lo <= x <= hi]
    every = [_day_before(lo, -i) for i in range(3)]
    d["window"] = {"from": lo, "to": hi, "days_read": days,
                   "days_not_saved": [x for x in every if x not in days]}
    for key in ("restarts", "pod_starts", "node_moves", "events", "images", "settings",
                "hidden"):
        d[key] = []
    if not days:
        sec.unknown("changes near the start", f"no saved day from {lo} to {hi}")
    else:
        for x in d["window"]["days_not_saved"]:
            sec.unknown(f"changes on {x}", "no saved snapshot for this day")
    # pods.json keeps a restart (and a pod's start) until the next one, and
    # events.json keeps an event for a while, so one change can show on
    # more than one saved day: each is counted once, on the first day seen.
    seen_before: set[tuple] = set()

    def new(*key: Any) -> bool:
        if key in seen_before:
            return False
        seen_before.add(key)
        return True

    # The nodes of the pool's servers on the last day read, to tell a node
    # move; None (with why) when they are not known, so nothing is compared.
    prior = [x for x in ctx.saved if x < lo]
    last_nodes: Optional[set[str]] = None
    last_why = f"no saved day before {lo} to compare with"
    if prior:
        kp = _kube(ctx, prior[-1])
        pods, pwhy = _pool_pods(ctx, look, prior[-1], kp)
        if kp.pods is None:
            last_why = f"no pods.json on {prior[-1]} ({kp.pods_why})"
        elif pwhy:
            last_why = f"the pool's servers on {prior[-1]} are not known ({pwhy})"
        else:
            last_nodes = {stalls.pod_entry(kp.pods[p]).get("node") for p in pods
                          if p in kp.pods} - {None}
    for day in days:
        k = _kube(ctx, day)
        pods_file = ctx.abs(_pods_rel(day, ctx.namespace))
        events_file = ctx.abs(f"snapshots/{day}/cluster-config/{ctx.namespace}/events.json")
        pods, pwhy = _pool_pods(ctx, look, day, k)
        if k.pods is None:
            sec.unknown(f"pods on {day}", k.pods_why)
        elif pwhy:
            # Sharing the namespace, the pool's pods are only known from its
            # series: with none read, no restart, start or node is checked.
            sec.unknown(f"restarts, pod starts and node moves on {day}",
                        f"the pool's servers that day are not known ({pwhy})")
            last_nodes, last_why = None, f"the pool's servers on {day} are not known"
        else:
            nodes: dict[str, str] = {}
            for pod in sorted(pods):
                obj = k.pods.get(pod)
                if obj is None:
                    continue
                e = stalls.pod_entry(obj)
                if e.get("node"):
                    nodes.setdefault(e["node"], pod)
                for c in e.get("containers") or []:
                    term = c.get("last_terminated") or {}
                    if _in(stalls._ts(term.get("finishedAt")), start, end) and \
                            new("restart", pod, c.get("name"), term.get("finishedAt")):
                        d["restarts"].append({"day": day, "pod": pod, "container": c.get("name"),
                                              "finished_at": term.get("finishedAt"),
                                              "reason": term.get("reason"),
                                              "restart_count": c.get("restart_count")})
                        sec.fact(f"server {pod} restarted ({c.get('name')}, "
                                 f"{term.get('reason') or 'no reason given'})",
                                 term.get("finishedAt"), pods_file,
                                 f"items[metadata.name={pod}].status.containerStatuses"
                                 f"[name={c.get('name')}].lastState.terminated.finishedAt")
                st_at = (obj.get("status") or {}).get("startTime")
                if _in(stalls._ts(st_at), start, end) and new("start", pod, st_at):
                    d["pod_starts"].append({"day": day, "pod": pod, "started_at": st_at})
                    sec.fact(f"server {pod} started", st_at, pods_file,
                             f"items[metadata.name={pod}].status.startTime")
            if last_nodes is None:
                sec.unknown(f"node moves on {day}", last_why)
            else:
                for node in sorted(set(nodes) - last_nodes):
                    pod = nodes[node]
                    d["node_moves"].append({"day": day, "node": node, "pod": pod})
                    sec.fact(f"server {pod} runs on a node the pool's servers were not on the "
                             f"day before ({day})", node, pods_file,
                             f"items[metadata.name={pod}].spec.nodeName")
            last_nodes = set(nodes)
        # Events are read whether or not pods.json was saved.
        if k.events is None:
            sec.unknown(f"events on {day}", k.events_why)
        else:
            if pwhy:
                sec.unknown(f"pod events on {day}", f"the pool's servers that day are not "
                            f"known ({pwhy}), so only node events were read")
            elif k.pods is None and not ctx.cluster.narrows_by_label(ctx.pool_id):
                sec.unknown(f"pod events on {day}", "no pods.json, so only the events of the "
                            "servers in the saved series were read")
            for ev in k.events:
                obj = ev.get("involvedObject") or {}
                if obj.get("kind") == "Pod" and (pwhy or obj.get("name") not in pods):
                    continue
                if obj.get("kind") not in ("Pod", "Node"):
                    continue
                if ev.get("type") != "Warning" and ev.get("reason") not in EVENT_REASONS:
                    continue
                ts = next((x for x in ("lastTimestamp", "eventTime", "firstTimestamp")
                           if ev.get(x)), "lastTimestamp")
                at = ev.get(ts)
                if not _in(stalls._ts(at), start, end):
                    continue
                if not new("event", obj.get("kind"), obj.get("name"), ev.get("reason"), at):
                    continue
                name = (ev.get("metadata") or {}).get("name")
                pick = f"metadata.name={name}" if name else f"{ts}={at}"
                d["events"].append({"day": day, "reason": ev.get("reason"),
                                    "object": f"{obj.get('kind')}/{obj.get('name')}",
                                    "at": at, "type": ev.get("type"),
                                    "message": stalls._short(str(ev.get("message") or ""))})
                sec.fact(f"event {ev.get('reason')} on {obj.get('kind')} {obj.get('name')}",
                         at, events_file, f"items[{pick}].{ts}")
        _change_record(ctx, sec, day)
    _series_changes(ctx, sec, look, prior[-1:] + days, set(days))
    _rollouts(ctx, sec, prior[-1:] + days, set(days))
    d["seen"] = sum(len(d[k]) for k in ("restarts", "pod_starts", "node_moves", "events",
                                        "images", "settings", "series_changes", "rollouts"))
    # What was not read is counted next to what was seen: "no change seen"
    # covers only the parts read.
    d["parts_not_read"] = len(sec.not_known)
    part = " in the parts read" if d["parts_not_read"] else ""
    d["words"] = (f"no change seen near the start{part}" if d["seen"] == 0 else
                  f"{d['seen']} change{'s' if d['seen'] != 1 else ''} seen near the start{part}")
    if d["parts_not_read"]:
        d["words"] += f" ({d['parts_not_read']} not read: see not_known)"
    sec.fact(f"changes seen from {lo} to {hi}{part} (restarts, pod starts, node moves, events, "
             "images, settings, series that ended or began, Deployment rollouts)", d["seen"],
             at="seen")
    sec.fact("parts of the change check not read (each is in not_known)", d["parts_not_read"],
             at="parts_not_read")
    sec.fact("what the change check saw near the start", d["words"], at="words")
    return sec


def _spans(cells: Mapping[tuple, list]) -> dict[str, tuple[int, int]]:
    """pod -> (first hour read, last hour read), from hourly cells."""
    out: dict[str, tuple[int, int]] = {}
    for grp, row in cells.items():
        pod = grp[0] if grp else None
        read = [h for h, c in enumerate(row) if c is not None]
        if not pod or not read:
            continue
        a, b = out.get(pod, (read[0], read[-1]))
        out[pod] = (min(a, read[0]), max(b, read[-1]))
    return out


def _series_changes(ctx: Context, sec: Section, look: Optional[Look], days: list[str],
                    window: set[str]) -> None:
    """Servers and router pods whose saved series ended or began, per
    window day. A rollout or a router swapped for one with a new name shows
    here even when pods.json and the events were saved after the old pods
    were gone: their series stop and new ones start. `days` is the saved
    day before the window (when there is one), then the window days read.

    A pod began on a day when the day before holds no series of it (with
    no day before, when its first reading is after 00:00). It ended when
    its last reading is before 23:00 and the next day holds none of it
    (with no next day, on its last reading alone), or when the day before
    held it and this day holds none. "The day before" and "the next day"
    are the calendar day before and after, saved and read: an older or a
    later saved day can't tell on which day in between a pod began or
    ended."""
    d = sec.data
    d["series_changes"] = []
    d["series_read"] = {}
    server = look if look is not None and look.side == "servers" else (
        _first_look(ctx, REQUESTS, "the servers' finished requests")
        or look_for(ctx, RUNNING, "the servers' running requests"))
    router = look_for(ctx, READY, "the router's ready servers", side="router")
    for side, lk, by in (("servers", server, ("pod", ctx.role_label)),
                         ("router", router, ("pod",))):
        d["series_read"][side] = lk.metric if lk is not None else None
        spans: list[Optional[dict[str, tuple[int, int]]]] = []
        for day in days:
            sp: Optional[dict[str, tuple[int, int]]] = None
            if side == "router" and not _has_router(ctx, day):
                why: Optional[str] = None     # no router in use that day: nothing to change
            elif lk is None:
                why = f"no per-pod {side} series is saved"
            else:
                cells, why = ctx.cells(lk, day, by)
                sp = _spans(cells) if why is None else None
                if sp == {}:
                    sp, why = None, f"no pod in the saved {lk.metric} series"
            spans.append(sp)
            if why and day in window:
                sec.unknown(f"{side} series that ended or began on {day}", why)
        for i, day in enumerate(days):
            cur = spans[i]
            if day not in window or cur is None:
                continue
            prev = spans[i - 1] if i > 0 and days[i - 1] == _day_before(day) else None
            prev_day = days[i - 1] if prev is not None else None
            # With the calendar day after not saved, judge as on the last day.
            last = i == len(days) - 1 or days[i + 1] != _day_before(day, -1)
            nxt = None if last else spans[i + 1]
            began = [{"pod": p, "first_hour": _hhmm(a)} for p, (a, _b) in sorted(cur.items())
                     if (p not in prev if prev is not None else a > 0)]
            ended = [{"pod": p, "last_hour": _hhmm(b)} for p, (_a, b) in sorted(cur.items())
                     if b < HOURS - 1 and (last or (nxt is not None and p not in nxt))]
            if prev is not None:
                # Gone since the day before, unless that day (in the window)
                # already counted it ending.
                counted = prev_day in window
                ended += [{"pod": p, "last_hour": None} for p, (_a, b) in sorted(prev.items())
                          if p not in cur and not (counted and b < HOURS - 1)]
            if not began and not ended:
                continue
            ended.sort(key=lambda e: e["pod"])
            key = f"{day}/{side}"
            d["series_changes"].append({
                "id": key, "day": day, "side": side, "metric": lk.metric if lk else None,
                "since": prev_day, "began": began, "ended": ended,
                "began_pods": ", ".join(e["pod"] for e in began) or None,
                "ended_pods": ", ".join(e["pod"] for e in ended) or None,
                "replaced": "yes" if began and ended else "no"})
            who = "servers" if side == "servers" else "router pods"
            if began:
                sec.fact(f"{who} whose series began on {day}", ", ".join(
                    e["pod"] for e in began), at=f"series_changes[id={key}].began_pods")
            if ended:
                sec.fact(f"{who} whose series ended on {day}", ", ".join(
                    e["pod"] for e in ended), at=f"series_changes[id={key}].ended_pods")
            if began and ended:
                sec.fact(f"{who} replaced on {day}: some series ended while others began "
                         "(a rollout or a replacement)", True,
                         at=f"series_changes[id={key}].replaced")


#: The annotation Kubernetes steps on a Deployment at each rollout.
REVISION = "deployment.kubernetes.io/revision"


def _revisions(ctx: Context, day: str
               ) -> tuple[Optional[dict[str, Any]], Optional[str], list[str]]:
    """(name -> revision, why not known, Deployments not told): the
    revision of each of the pool's Deployments in the day's saved
    deployments.json. One that may be the pool's but can't be told
    (several pools in the namespace, no label to tell) is listed apart;
    one with no revision annotation maps to None."""
    from ascender import stalls
    from ascender.changes import diff
    from ascender.collect import infer
    snap = ctx.ws / "snapshots" / day
    p = snap / "cluster-config" / ctx.namespace / "deployments.json"
    if not p.is_file():
        return None, (stalls._not_collected(snap, (f"cluster-config:{ctx.namespace}/deployments",
                                                   "cluster-config")) or "not found in the snapshot"), []
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"deployments.json can't be read: {exc}", []
    out: dict[str, Any] = {}
    untold: list[str] = []
    for obj in infer.items(doc):
        meta = obj.get("metadata") or {}
        pools, told = diff.workload_pools(obj, "deployments", ctx.namespace, ctx.cluster)
        if ctx.pool_id not in pools:
            continue
        if told:
            out[str(meta.get("name"))] = (meta.get("annotations") or {}).get(REVISION)
        else:
            untold.append(str(meta.get("name")))
    return out, None, sorted(untold)


def _rollouts(ctx: Context, sec: Section, days: list[str], window: set[str]) -> None:
    """The pool's Deployments whose revision stepped between one saved day
    and the next (issue 245). Kubernetes steps the revision at each
    rollout, so this names a rollout even when pods.json, the events and
    the series were saved after it, and counts several rollouts in one
    evening as more than one step. `days` is the saved day before the
    window (when there is one), then the window days read. Only
    deployments.json is read: the ReplicaSets behind each revision are
    not collected."""
    d = sec.data
    d["rollouts"] = []
    read = [_revisions(ctx, day) for day in days]
    for i, day in enumerate(days):
        if day not in window:
            continue
        cur, why, untold = read[i]
        if untold:
            sec.unknown(f"rollouts of {', '.join(untold)} on {day}", "several pools share the "
                        "namespace and these Deployments' labels don't tell which is this pool's")
        if cur is None:
            sec.unknown(f"Deployment rollouts on {day}", why)
            continue
        if i == 0:
            sec.unknown(f"Deployment rollouts on {day}", "no saved day before it to compare "
                        "the revisions with")
            continue
        prev, pwhy, _untold = read[i - 1]
        if prev is None:
            sec.unknown(f"Deployment rollouts on {day}", f"the revisions on {days[i - 1]} are "
                        f"not known ({pwhy})")
            continue
        file = ctx.abs(f"snapshots/{day}/cluster-config/{ctx.namespace}/deployments.json")
        for name in sorted(set(cur) & set(prev)):
            a, b = prev[name], cur[name]
            if a is None or b is None:
                if a != b:
                    sec.unknown(f"Deployment {name} rollouts on {day}", "no revision "
                                f"annotation on {days[i - 1] if a is None else day}")
                continue
            if str(a) == str(b):
                continue
            try:
                steps: Optional[int] = int(b) - int(a)
            except (TypeError, ValueError):
                steps = None
            key = f"{day}/{name}"
            d["rollouts"].append({"id": key, "day": day, "deployment": name,
                                  "since": days[i - 1], "from": str(a), "to": str(b),
                                  "steps": steps})
            sec.fact(f"Deployment {name} rolled out by {day} (revision {a} on "
                     f"{days[i - 1]})", b, file,
                     f"items[metadata.name={name}].metadata.annotations.{REVISION}")
            if steps is not None and steps > 1:
                sec.fact(f"Deployment {name}: revision steps from {days[i - 1]} to {day} "
                         "(more than one rollout)", steps, at=f"rollouts[id={key}].steps")


def _has_router(ctx: Context, day: str) -> bool:
    view = ctx.view(day)
    return view is not None and bool(view.epps or view.epp_match)


def _change_record(ctx: Context, sec: Section, day: str) -> None:
    """Image and setting changes in changes/<day>.json, and what it could
    not compare."""
    d = sec.data
    p = ctx.ws / "changes" / f"{day}.json"
    if not p.is_file():
        sec.unknown(f"the change record of {day}", "the change check has not run for this day "
                    "(changes/<day>.json)")
        return
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        sec.unknown(f"the change record of {day}", f"it can't be read: {exc}")
        return
    file = str(p)
    for c in (doc.get("versions") or {}).get("changes") or []:
        if c.get("pool") not in (None, ctx.pool_id):
            continue
        d["images"].append({"day": day, "object": c.get("object"), "kind": c.get("kind"),
                            "component": c.get("component")})
        sec.fact(f"an image {c.get('kind')} on {day}", c.get("object"), file,
                 f"versions.changes[object={c.get('object')}].object")
    for c in (doc.get("config") or {}).get("changes") or []:
        if ctx.pool_id not in (c.get("pools") or [ctx.pool_id]):
            continue
        d["settings"].append({"day": day, "object": c.get("object"), "kind": c.get("kind"),
                              "fields": len(c.get("fields") or [])})
        sec.fact(f"a setting {c.get('kind')} on {day}", c.get("object"), file,
                 f"config.changes[object={c.get('object')}].object")
    cfg = doc.get("config") or {}
    hidden = {"day": day, "withheld_both_days": cfg.get("withheld_both_days"),
              "cant_tell": len(cfg.get("cant_tell") or []),
              "not_known": len(cfg.get("not_known") or [])
              + len((doc.get("versions") or {}).get("not_known") or []),
              "not_compared": {k: v for k, v in sorted((doc.get("status") or {}).items())
                               if not str(v).startswith("compared")}}
    d["hidden"].append(hidden)
    if isinstance(cfg.get("withheld_both_days"), int):
        sec.fact(f"setting values hidden on both days, so the change record can't compare "
                 f"them ({day})", cfg["withheld_both_days"], file, "config.withheld_both_days")
    for part, why in hidden["not_compared"].items():
        sec.fact(f"the change record did not compare {part} on {day}", why, file,
                 f"status.{part}")


# --------------------------------------------------------------------------- #
# The floor
# --------------------------------------------------------------------------- #


def _load(ws: Path, case_id: str) -> dict[str, Any]:
    from ascender.cases import store
    try:
        return store.LocalWorkQueue(ws).get(case_id)
    except store.CaseError as exc:
        raise SurveyError(str(exc)) from None


def floor(ws: Path, case_id: str, *, by: str = "agent session",
          metric: Optional[str] = None) -> dict[str, Any]:
    """Run the three floor checks; write cases/ID/floor.json and its copy in
    each of the finding's studies. Returns {"file", "copies", "doc"}."""
    ws = Path(ws).resolve()
    case = _load(ws, case_id)
    studies = _studies(case)
    if not studies:
        raise SurveyError(f"{case_id} has no study yet; open it first (`ascender case open "
                          f"{case_id}`)")
    ctx = Context(ws, case)
    look, server, notes = choose_looks(ctx, metric)
    doc = _head(ctx, FLOOR_SCHEMA)
    doc["measure"] = look.out() if look else None
    doc["server_measure"] = server.out() if server else None
    doc["measure_notes"] = notes
    doc["onset"] = check_onset(ctx, look).out()
    doc["spread"] = check_spread(ctx, server).out()
    doc["change"] = check_change(ctx, server).out()
    out = floor_path(ws, case_id)
    _check_facts(doc, FLOOR_FILE, ws / str(studies[0]["path"]))
    raw = _write_json(out, doc)
    copies = []
    for s in studies:
        p = ws / str(s["path"]) / FLOOR_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
        copies.append(str(p.relative_to(ws)))
    import hashlib
    digest = hashlib.sha256(raw).hexdigest()
    n = sum(len(doc[k]["facts"]) for k in FLOOR_CHECKS)
    _event(ws, case, FLOOR_EVENT, by=by, key=["floor", digest],
           detail={"file": str(out.relative_to(ws)), "copies": copies, "facts": n,
                   "not_cited": len(doc["not_cited"]), "sha256": digest,
                   "flag_days": ctx.flag_days})
    return {"file": out, "copies": copies, "doc": doc}


# --------------------------------------------------------------------------- #
# The toolbox
# --------------------------------------------------------------------------- #


@dataclass
class Options:
    """What a toolbox check is asked (CLI options)."""
    metric: Optional[str] = None
    label: Optional[str] = None
    servers: list[str] = field(default_factory=list)
    against: list[str] = field(default_factory=list)
    hours: list[int] = field(default_factory=list)
    against_hours: list[int] = field(default_factory=list)
    days: list[str] = field(default_factory=list)
    against_days: list[str] = field(default_factory=list)
    q: Optional[float] = None

    def out(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [])}


def parse_hours(text: Optional[str]) -> list[int]:
    """'7-12' (07:00 to 12:00, the end not included), '3', or '0-6,18-24'."""
    if not text:
        return []
    out: set[int] = set()
    for part in str(text).split(","):
        part = part.strip()
        m = re.match(r"^(\d{1,2})(?:\s*-\s*(\d{1,2}))?$", part)
        if not m:
            raise SurveyError(f"hours {part!r}: use like 7-12 (from 07:00 to 12:00) or 3")
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) is not None else a + 1
        if not 0 <= a < b <= HOURS:
            raise SurveyError(f"hours {part!r}: from 0 to 24, the start before the end")
        out.update(range(a, b))
    return sorted(out)


def _days_ok(ctx: Context, days: Iterable[str], what: str) -> list[str]:
    out = []
    for x in days:
        if not _DAY.match(str(x)):
            raise SurveyError(f"{what} {x!r}: use YYYY-MM-DD")
        if x not in ctx.saved:
            raise SurveyError(f"{what} {x}: no saved snapshot for that day")
        out.append(str(x))
    return out


def _next_number(folder: Path) -> int:
    nums = [int(m.group(1)) for p in folder.glob("*.json") if (m := _NUMBERED.match(p.name))]
    return max(nums, default=0) + 1


def _first_look(ctx: Context, names: Iterable[str], chosen: str, **kw: Any) -> Optional[Look]:
    for name in names:
        lk = look_for(ctx, name, chosen, **kw)
        if lk is not None:
            return lk
    return None


def _counter_day(ctx: Context, look: Optional[Look], day: str) -> tuple[Optional[float],
                                                                        Optional[str]]:
    """A counter's increase over one day, pool-wide. Only a day read whole
    (every hour, every server) has a total: a sum over the hours or servers
    read is not the day's, so it is None with why."""
    if look is None:
        return None, "not saved"
    row, why = pool_hours(ctx, look, day)
    if why:
        return None, why
    gap = gap_why(ctx, look, day, row)
    if gap:
        return None, gap
    return total(look.kind, row), None


def _mean(xs: Iterable[Optional[float]]) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def tool_load_and_mix(ctx: Context, opts: Options) -> Section:
    from ascender.snapshot import labels
    sec = Section("load_and_mix")
    d = sec.data
    req = (look_for(ctx, opts.metric, "asked for") if opts.metric else None) or \
        _first_look(ctx, REQUESTS, "the servers' finished requests") or \
        _first_look(ctx, EPP_REQUESTS, "the router's requests", side="router")
    prompt = look_for(ctx, PROMPT_TOKENS, "the servers' prompt tokens")
    output = look_for(ctx, OUTPUT_TOKENS, "the servers' output tokens")
    queries = _first_look(ctx, CACHE_QUERIES, "the servers' prefix cache queries")
    hits = _first_look(ctx, CACHE_HITS, "the servers' prefix cache hits")
    d["read"] = {k: (lk.metric if lk else None) for k, lk in (
        ("requests", req), ("prompt_tokens", prompt), ("output_tokens", output),
        ("cache_queries", queries), ("cache_hits", hits))}
    for k, lk in (("requests", req), ("prompt tokens", prompt), ("output tokens", output)):
        if lk is None:
            sec.unknown(k, "not saved on the days read")
    if queries is None or hits is None:
        sec.unknown("new (uncached) prompt text", "the prefix cache counters are not saved")
    per_day: dict[str, dict[str, Optional[float]]] = {}
    for day in ctx.before + ctx.days:
        got = {}
        for k, lk in (("requests", req), ("prompt tokens", prompt), ("output tokens", output),
                      ("prefix cache queries", queries), ("prefix cache hits", hits)):
            got[k], why = _counter_day(ctx, lk, day)
            if why and lk is not None:
                sec.unknown(f"{k} on {day}", why)
        r, p, o = got["requests"], got["prompt tokens"], got["output tokens"]
        qq, hh = got["prefix cache queries"], got["prefix cache hits"]
        hit_share = ratio(hh, qq)
        per_day[day] = {"requests": _r(r),
                        "prompt_tokens_per_request": _r(ratio(p, r)),
                        "output_tokens_per_request": _r(ratio(o, r)),
                        "uncached_prompt_share": (_r(1 - hit_share) if hit_share is not None
                                                  else None)}
    d["days"] = per_day
    keys = ("requests", "prompt_tokens_per_request", "output_tokens_per_request",
            "uncached_prompt_share")
    d["before"] = {k: _r(_mean(per_day[x][k] for x in ctx.before)) for k in keys}
    d["after"] = {k: _r(_mean(per_day[x][k] for x in ctx.days)) for k in keys}
    d["ratio"] = {k: _r(ratio(d["after"][k], d["before"][k])) for k in keys}
    if not ctx.before:
        sec.unknown("before and after", "no saved day before the first flag day")
    words = {"requests": "requests per day", "prompt_tokens_per_request":
             "prompt tokens per request", "output_tokens_per_request": "output tokens per request",
             "uncached_prompt_share": "the share of prompt text not in the prefix cache"}
    for k in keys:
        sec.fact(f"{words[k]} on the flag days", d["after"][k], at=f"after.{k}")
        sec.fact(f"{words[k]} on the days before", d["before"][k], at=f"before.{k}")
        sec.fact(f"{words[k]}, flag days against the days before (times)", d["ratio"][k],
                 at=f"ratio.{k}")
    rr = d["ratio"]["requests"]
    d["same_load"] = None if rr is None else ("yes" if off(rr) is None else "no")
    sec.fact("the same load before and after (within a quarter)", d["same_load"],
             at="same_load")
    _share(ctx, sec, opts, labels)
    return sec


def _share(ctx: Context, sec: Section, opts: Options, labels: Any) -> None:
    """One label's share of the router's requests (labels.share_by), before
    and on the flag days.

    A router series with no value for the label is not a sender or tier
    called "None" (share_by names it so): its requests stay in the total, as
    one group "no label", and a fact says how many there were. A real value
    spelled "None" stays its own value. If a real value is spelled "no
    label", the group's key gets brackets until it is not a real value, and
    a fact names the key used."""
    from ascender import goals
    d = sec.data
    look = _first_look(ctx, EPP_REQUESTS, "the router's requests", side="router")
    if look is None:
        sec.unknown("one sender's or tier's share", "the router's request counter is not saved")
        return
    label = opts.label
    if label is None:
        for day in ctx.days + ctx.before:
            names = labels.label_names(ctx.snap(day), prefix=look.folder).get(look.folder) or []
            hit = [x for x in labels.OBJECTIVE_LIKE if x in names]
            if hit:
                label = hit[0]
                break
    if label is None:
        sec.unknown("one sender's or tier's share", f"{look.metric} has no sender or tier "
                    "label (say one with --label)")
        return

    def split_none(day: str, epp: str, elabel: str) -> tuple[float, float, int]:
        """(increase of series with no value for `label`, increase and count
        of series whose value is the text "None"): share_by puts both under
        "None". No value: the label is missing, or a JSON null in a broken or
        hand-made file. Same sum as share_by (a reset counts its new value).
        A later fix: share_by says itself which series had no value."""
        pts: dict[tuple, list[tuple[float, float]]] = {}
        for _m, f in labels.series_files(ctx.snap(day), look.folder):
            for r in labels._results(f):
                m = r.get("metric", {})
                if m.get(elabel) != epp or str(m.get(label)) != "None":
                    continue
                pts.setdefault(tuple(sorted(m.items())), []).extend(
                    (float(t), float(v)) for t, v in r.get("values", []))
        none_inc, real_inc, real_n = 0.0, 0.0, 0
        for key, p in pts.items():
            p.sort()
            inc = sum((b - a) if b >= a else b for (_, a), (_, b) in zip(p, p[1:]))
            if dict(key).get(label) is not None:
                real_inc, real_n = real_inc + inc, real_n + 1
            else:
                none_inc += inc
        return none_inc, real_inc, real_n

    real: dict[str, dict[str, float]] = {}
    unlabelled: dict[str, float] = {}
    for day in ctx.before + ctx.days:
        view = ctx.view(day)
        epps = list((view.epp_match or {}).get("values") or view.epps or []) if view else []
        if not epps:
            sec.unknown(f"shares on {day}", "no router in use for the pool that day")
            continue
        elabel = str((view.epp_match or {}).get("label") or goals.EPP_LABEL)
        if not any(labels.series_files(ctx.snap(day), look.folder)):
            # Not saved that day: no share was read. Never count it as 0.
            sec.unknown(f"shares on {day}", f"{look.metric} not saved that day")
            continue
        by: dict[str, float] = {}
        none = 0.0
        unread = []
        for e in epps:
            got = labels.share_by(ctx.snap(day), look.folder, label, epp=e, epp_label=elabel)
            if not got:
                unread.append(e)
            if "None" in got:
                no_inc, real_inc, real_n = split_none(day, e, elabel)
                none += round(no_inc)
                got = {k: v for k, v in got.items() if k != "None"}
                if real_n:
                    got["None"] = {"increase": round(real_inc)}
            for v, row in got.items():
                by[v] = by.get(v, 0.0) + float(row["increase"])
        if unread:
            # A share of the routers read is not the pool's share.
            sec.unknown(f"shares on {day}", f"{look.metric} not saved for "
                        f"{', '.join(unread)} that day (a router in use)")
            continue
        if not sum(by.values()) + none:
            sec.unknown(f"shares on {day}", f"no {label} requests read for the pool that day")
            continue
        real[day], unlabelled[day] = by, none
    # The group's key is never a real value of the label.
    no = "no label"
    while any(no in by for by in real.values()):
        no = f"({no})"
    shares: dict[str, dict[str, Any]] = {}
    for day, by in real.items():
        if unlabelled[day]:
            by = dict(by, **{no: unlabelled[day]})
        tot = sum(by.values())
        shares[day] = {v: _r(x / tot) for v, x in sorted(by.items())}
    values = sorted({v for s in shares.values() for v in s})
    before = {v: _r(_mean(shares[x].get(v, 0.0) for x in ctx.before if x in shares))
              for v in values}
    after = {v: _r(_mean(shares[x].get(v, 0.0) for x in ctx.days if x in shares))
             for v in values}
    change = {v: _r(after[v] - before[v]) if after[v] is not None and before[v] is not None
              else None for v in values}
    d["share_by"] = {"label": label, "metric": look.metric, "days": shares, "before": before,
                     "after": after, "change": change}
    n_none = int(sum(unlabelled.values()))
    if n_none:
        sb = d["share_by"]
        sb["no_label_key"] = no
        sb["no_label_requests"] = {x: int(n) for x, n in sorted(unlabelled.items())}
        sb["no_label_requests_total"] = n_none
        sec.fact(f"requests with no {label} label on the days read (in the total, "
                 f"as {no!r})", n_none, at="share_by.no_label_requests_total")
        for x, n in sorted(unlabelled.items()):
            sec.fact(f"requests with no {label} label on {x}", int(n),
                     at=f"share_by.no_label_requests.{x}")
        if no != "no label":
            sec.fact(f"the key for requests with no {label} label (a real {label} value "
                     "is 'no label')", no, at="share_by.no_label_key")
        sec.unknown(f"the {label} of {n_none} requests on the days read",
                    f"their router series have no {label} label; they count in the total "
                    f"as {no!r}, not as a {label} value")
    # The unlabelled group is not a sender or tier: it is never "the value".
    moved = sorted((v for v in values if change[v] is not None and v != no),
                   key=lambda v: (-abs(change[v]), v))
    if moved:
        v = moved[0]
        d["share_by"]["most_changed"] = v
        sec.fact(f"the {label} value whose share changed most", v, at="share_by.most_changed")
        sec.fact(f"the share of {label} {v} on the flag days", after[v],
                 at=f"share_by.after.{v}")
        sec.fact(f"the share of {label} {v} on the days before", before[v],
                 at=f"share_by.before.{v}")


def _spread_of(xs: Sequence[float]) -> tuple[Optional[float], Optional[float]]:
    """(coefficient of variation, max over median) of servers' work."""
    xs = [x for x in xs if x is not None]
    if len(xs) < 2:
        return None, None
    mean = sum(xs) / len(xs)
    med = statistics.median(xs)
    return (statistics.pstdev(xs) / mean if mean else None,
            max(xs) / med if med else None)


def _less_even(before: Optional[float], after: Optional[float], r: Optional[float]
               ) -> Optional[str]:
    """'yes' when work spread a quarter or more less evenly than before. A
    spread about even before (under EVEN) has no useful ratio: then 'yes'
    when it is uneven now, 'no' when it is about even still."""
    if before is None or after is None:
        return None
    if before < EVEN:
        return "yes" if after >= EVEN else "no"
    return "yes" if r is not None and r >= 1 + OFF else "no"


def tool_router(ctx: Context, opts: Options) -> Section:
    sec = Section("router")
    d = sec.data
    work = (look_for(ctx, opts.metric, "asked for") if opts.metric else None) or \
        _first_look(ctx, REQUESTS, "the servers' finished requests") or \
        look_for(ctx, RUNNING, "the servers' running requests")
    d["work"] = work.out() if work else None
    d["roles"] = {}
    if work is None:
        sec.unknown("how work spread over the servers", "no per-server work series is saved")
    else:
        rows: dict[str, dict[str, Any]] = {}
        for day in ctx.before + ctx.days:
            cells, why = ctx.server_cells(work, day)
            if why:
                sec.unknown(f"work per server on {day}", why)
            per_role: dict[str, list[float]] = {}
            for (pod, role), row in cells.items():
                v = value(work, row)
                if v is not None:
                    per_role.setdefault(role, []).append(v)
            for role, xs in per_role.items():
                cv, mx = _spread_of(xs)
                rows.setdefault(role, {})[day] = {"servers": len(xs), "cv": _r(cv),
                                                  "max_over_median": _r(mx)}
        for role, by_day in sorted(rows.items()):
            before = _r(_mean(by_day.get(x, {}).get("cv") for x in ctx.before))
            after = _r(_mean(by_day.get(x, {}).get("cv") for x in ctx.days))
            servers = max((v["servers"] for v in by_day.values()), default=0)
            r = _r(ratio(after, before))
            less_even = _less_even(before, after, r)
            d["roles"][role] = {"days": by_day, "cv_before": before, "cv_after": after,
                                "cv_ratio": r, "less_even": less_even, "servers": servers}
            if servers < 2:
                sec.unknown(f"how work spread over the {role} servers",
                            "fewer than two servers: nothing to spread over")
                continue
            sec.fact(f"how unevenly work spread over the {role} servers on the flag days "
                     "(coefficient of variation)", after, at=f"roles.{role}.cv_after")
            sec.fact(f"how unevenly work spread over the {role} servers on the days "
                     "before", before, at=f"roles.{role}.cv_before")
            sec.fact(f"work spread less evenly over the {role} servers (a quarter or more)",
                     less_even, at=f"roles.{role}.less_even")
    _router_series(ctx, sec)
    return sec


def _router_series(ctx: Context, sec: Section) -> None:
    """The router's own ready and stale servers, when it has them."""
    from ascender import steps as st
    d = sec.data
    d["router"] = {}
    for day in ctx.before + ctx.days:
        view = ctx.view(day)
        if view is None or not (view.epps or view.epp_match):
            why = view.epp_why if view is not None else "the pool is not in cluster.yaml"
            sec.unknown(f"the router on {day}", f"no router in use for the pool ({why})")
            continue
        from ascender import goals
        keep = goals.epp_keep(view)
        row: dict[str, Any] = {"epps": list(view.epps or [])}
        for name, metric, how in (("ready_min", READY, "min"), ("stale_max", STALE, "max")):
            t = st.gauge_steps(ctx.series(day), metric, day, keep=keep, how=how)
            vals = [v for v in (t.groups.get(()) or []) if v is not None] if t.known else []
            row[name] = _r(min(vals) if how == "min" else max(vals)) if vals else None
            if not vals:
                sec.unknown(f"{metric} on {day}", t.why or "no point that day")
        d["router"][day] = row
        if row.get("ready_min") is not None:
            sec.fact(f"the fewest servers the router saw ready on {day}", row["ready_min"],
                     at=f"router.{day}.ready_min")
        if row.get("stale_max") is not None:
            sec.fact(f"the most stale servers the router saw on {day}", row["stale_max"],
                     at=f"router.{day}.stale_max")


def tool_measurement(ctx: Context, opts: Options, look: Optional[Look]) -> Section:
    from ascender.changes import metrics as cmetrics
    sec = Section("measurement")
    d = sec.data
    days = ctx.before + ctx.days
    d["epps_in_use"], d["series_count"], d["not_collected"] = {}, {}, {}
    d["goal_windows"], d["measure_hours_not_read"], d["measure_saved"] = {}, {}, {}
    d["measure_servers_not_read"] = {}
    for day in days:
        p = ctx.snap(day) / "verdict" / "summary.json"
        try:
            doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
        except (OSError, ValueError):
            doc = None
        sp = ((doc.get("pools") or {}).get(ctx.pool_id) if isinstance(doc, Mapping)
              else None)
        # As goals.pool_views: no entry for the pool, a traffic check that
        # stopped its EPP rules, or no EPP named is not known, never "none".
        if doc is None:
            why = "the day has no verdict summary that can be read"
        elif not isinstance(sp, Mapping) or not sp:
            why = "the verdict summary has no entry for the pool"
        elif sp.get("epp_rules_stopped"):
            why = (f"the traffic check stopped the pool's EPP rules that day (traffic "
                   f"{sp.get('traffic_status')}), so which router served it is not known")
        elif not sp.get("epps_in_use"):
            why = "the verdict names no router in use for the pool"
        else:
            why = None
        if why:
            sec.unknown(f"the routers in use on {day}", why)
        else:
            epps = sorted(sp["epps_in_use"])
            d["epps_in_use"][day] = epps
            for e in epps:
                sec.fact(f"a router in use on {day}", e, str(p),
                         f"pools.{ctx.pool_id}.epps_in_use")
    sets = [tuple(v) for v in d["epps_in_use"].values()]
    d["routers_changed"] = None if len(sets) < 2 else ("yes" if len(set(sets)) > 1 else "no")
    if len(sets) < 2:
        sec.unknown("whether the routers in use changed",
                    "the routers in use were read on fewer than two days")
    sec.fact("the routers in use changed over the days read", d["routers_changed"],
             at="routers_changed")
    prev: Optional[Mapping[str, Any]] = None
    prev_day: Optional[str] = None
    for day in days:
        facts = cmetrics.count_facts(ctx.snap(day), ctx.namespace)
        cfile = cmetrics.count_file(ctx.snap(day), ctx.namespace)
        row: dict[str, Any] = {"status": facts.get("status"), "why": facts.get("why")}
        if prev is not None:
            dd = cmetrics.diff_counts(prev, facts)
            row["gone"] = [x["metric"] for x in dd["gone"]]
            row["appeared"] = [x["metric"] for x in dd["appeared"]]
            for k, words in (("gone", "a metric no longer saved"),
                             ("appeared", "a metric saved first")):
                src = cfile if k == "appeared" else cmetrics.count_file(
                    ctx.snap(prev_day), ctx.namespace)
                for name in row[k]:
                    sec.fact(f"{words} on {day}", name, str(src), f"counts.{name}")
        d["series_count"][day] = row
        if facts.get("status") == "collected":
            prev, prev_day = facts, day
        else:
            sec.unknown(f"the saved metric names on {day}", facts.get("why"))
        _not_collected(ctx, sec, day)
        _goal_window(ctx, sec, day)
    if look is not None:
        for day in days:
            row, why = pool_hours(ctx, look, day)
            d["measure_saved"][day] = "no" if why and not any(c is not None for c in row) \
                else "yes"
            # An hour counts as read only when every server that should
            # have a reading then has one (Context.missing).
            gaps = ctx.missing(look, day)
            d["measure_hours_not_read"][day] = sum(c is None or bool(g)
                                                   for c, g in zip(row, gaps))
            pods = sorted({x for g in gaps for x in g})
            d["measure_servers_not_read"][day] = pods
            if pods:
                sec.unknown(f"{look.metric} from every server on {day}",
                            f"no reading from {', '.join(pods)} in some hours")
            sec.fact(f"hours of {day} with no reading of {look.metric} on some or every "
                     "server (a gap or no point)",
                     d["measure_hours_not_read"][day], at=f"measure_hours_not_read.{day}")
        d["measure"] = look.out()
    else:
        sec.unknown("gaps in the measure", "no measure to read")
    return sec


def _not_collected(ctx: Context, sec: Section, day: str) -> None:
    p = ctx.snap(day) / "not_collected.json"
    if not p.is_file():
        sec.data["not_collected"][day] = None
        sec.unknown(f"what was not saved on {day}", "the day has no not_collected.json")
        return
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        sec.unknown(f"what was not saved on {day}", f"not_collected.json can't be read: {exc}")
        return
    rows = [e for e in doc if isinstance(e, Mapping)
            and e.get("pool") in (None, "_cluster", ctx.pool_id)] if isinstance(doc, list) else []
    sec.data["not_collected"][day] = [str(e.get("what")) for e in rows]
    if day not in ctx.days:
        return
    # "Saved before" needs a day before whose list could be read.
    read = [x for x in ctx.before if x < day and sec.data["not_collected"].get(x) is not None]
    before = {w for x in read for w in sec.data["not_collected"][x]}
    for e in rows:
        w = str(e.get("what"))
        if w in before:
            continue
        if read:
            sec.fact(f"not saved on {day} (and saved on the days before)", w, str(p),
                     f"[what={w}].what")
        else:
            sec.fact(f"not saved on {day}", w, str(p), f"[what={w}].what")
            sec.unknown(f"whether {w} not being saved on {day} is new",
                        "no day before has a not_collected.json that can be read")


def _goal_window(ctx: Context, sec: Section, day: str) -> None:
    gid = (ctx.case.get("goal") or {}).get("goal_id")
    if not gid:
        return
    g, p, why = goal_row(ctx, day, gid)
    if g is None:
        sec.unknown(f"the goal's windows on {day}", why)
        return
    out = {}
    for tier, t in sorted(((g.get("slo") or {}).get("tiers") or {}).items()):
        out[tier] = {k: t.get(k) for k in ("windows_not_read", "windows_too_few",
                                           "windows_missed", "result")}
        at = f"pools.{ctx.pool_id}.goals[id={gid}].slo.tiers.{tier}"
        for k, words in (("windows_not_read", "windows of the goal that could not be read"),
                         ("windows_too_few", "windows of the goal with too few requests")):
            if isinstance(t.get(k), int):
                sec.fact(f"{words} on {day} ({_tier(tier)})", t[k], str(p), f"{at}.{k}")
    sec.data["goal_windows"][day] = out


def tool_compare(ctx: Context, opts: Options) -> Section:
    sec = Section("compare")
    d = sec.data
    if not opts.metric:
        raise SurveyError("compare needs --metric: the saved series to compare")
    a_days = list(opts.days) or list(ctx.days)
    b_days = list(opts.against_days) or list(a_days)
    folder = _folder(opts.metric)
    kind = _kind(ctx, folder, a_days + b_days)
    if kind is None:
        raise SurveyError(f"{opts.metric} is not saved on the days asked "
                          f"({', '.join(sorted(set(a_days + b_days))) or 'none'})")
    look = Look(metric=opts.metric, folder=folder, kind=kind, chosen="asked for",
                q=opts.q if opts.q is not None else DEFAULT_Q,
                side="router" if folder.startswith(EPP_PREFIXES) else "servers")
    if not (opts.servers or opts.hours or opts.against_days):
        raise SurveyError("say what to compare: --servers (these servers against the other "
                          "servers of their role, or --against), --hours (these hours against "
                          "the other hours, or --against-hours), or --against-day (these days "
                          "against those)")
    if (opts.servers or opts.against) and look.side == "router":
        raise SurveyError(f"{opts.metric} is the router's, not a server's: compare hours or "
                          "days")
    # One thing differs between the groups, unless more are asked for:
    # servers alone are against the other servers of their role; hours
    # against the other hours; with hours or days asked, the servers stay.
    a_hours = list(opts.hours) or list(range(HOURS))
    if opts.against_hours:
        b_hours = list(opts.against_hours)
    elif opts.hours and not opts.against_days:
        b_hours = [h for h in range(HOURS) if h not in a_hours]
        if not b_hours:
            raise SurveyError("--hours is the whole day, so there are no other hours: say "
                              "--against-hours or --against-day")
    else:
        b_hours = list(a_hours)
    a_set = set(opts.servers) if opts.servers else None
    others = bool(a_set) and not (opts.against or opts.hours or opts.against_hours
                                  or opts.against_days)
    b_set = set(opts.against) if opts.against else (None if others else a_set)

    def pick(days: list[str], hours: list[int], servers: Optional[set[str]],
             not_servers: Optional[set[str]] = None, roles: Optional[set[str]] = None
             ) -> tuple[list, list[str], set[str]]:
        got, seen, seen_roles = [], set(), set()
        for day in days:
            if look.side == "router":
                row, why = pool_hours(ctx, look, day)
                if why:
                    sec.unknown(f"{look.metric} on {day}", why)
                got += [row[h] for h in hours]
                continue
            cells, why = ctx.server_cells(look, day)
            if why:
                sec.unknown(f"{look.metric} on {day}", why)
            for (pod, role), row in cells.items():
                if servers is not None and pod not in servers:
                    continue
                if not_servers is not None and pod in not_servers:
                    continue
                if roles is not None and role not in roles:
                    continue
                seen.add(pod)
                seen_roles.add(role)
                got += [row[h] for h in hours]
        return got, sorted(seen), seen_roles

    a_cells, a_seen, a_roles = pick(a_days, a_hours, a_set)
    if others:
        b_cells, b_seen, _r2 = pick(b_days, b_hours, None, a_set, a_roles)
    else:
        b_cells, b_seen, _r2 = pick(b_days, b_hours, b_set)
    differs = [w for w, same in (("servers", look.side == "router" or (not others and
                                                                       b_set == a_set)),
                                 ("hours", b_hours == a_hours), ("days", b_days == a_days))
               if not same]
    if not differs:
        raise SurveyError("the two groups are the same servers, hours and days: say what "
                          "differs (--against, --against-hours or --against-day)")
    av, bv = value(look, a_cells), value(look, b_cells)
    d["measure"] = look.out()
    d["a"] = {"days": a_days, "hours": [_hhmm(h) for h in a_hours],
              "servers": a_seen if look.side == "servers" else "the router",
              "cells_read": sum(c is not None for c in a_cells), "value": _r(av)}
    d["b"] = {"days": b_days, "hours": [_hhmm(h) for h in b_hours],
              "servers": b_seen if look.side == "servers" else "the router",
              "cells_read": sum(c is not None for c in b_cells), "value": _r(bv)}
    d["differs"] = ", ".join(differs)
    if others:
        d["b"]["chosen"] = "the other servers of the same role"
    d["ratio"] = _r(ratio(av, bv))
    d["off"] = off(d["ratio"]) or ("no" if d["ratio"] is not None else None)
    if a_set and not a_seen:
        sec.unknown("the servers asked", "none of them is in the saved series: "
                    + ", ".join(sorted(a_set)))
    sec.fact(f"{look.words()}, the first group", d["a"]["value"], at="a.value")
    sec.fact(f"{look.words()}, the group it is compared with", d["b"]["value"], at="b.value")
    sec.fact("what differs between the two groups", d["differs"], at="differs")
    sec.fact("the first group against the other (times)", d["ratio"], at="ratio")
    sec.fact("off by a quarter or more", d["off"], at="off")
    return sec


def check(ws: Path, case_id: str, tool: str, *, by: str = "agent session",
          study: Optional[str] = None, opts: Optional[Options] = None) -> dict[str, Any]:
    """Run one toolbox check; write <study>/checks/<n>-<tool>.json. Returns
    {"file", "doc"}."""
    if tool not in TOOLS:
        raise SurveyError(f"no tool {tool!r}; the tools are: {', '.join(TOOLS)}")
    ws = Path(ws).resolve()
    opts = opts or Options()
    if opts.q is not None and not 0 < opts.q < 1:
        raise SurveyError(f"--q {opts.q:g}: the quantile is a fraction between 0 and 1 "
                          "(0.9 for p90)")
    case = _load(ws, case_id)
    from ascender.cases import stages
    try:
        sp = stages.study_path(ws, case, study)
    except stages.StageError as exc:
        raise SurveyError(str(exc)) from None
    ctx = Context(ws, case)
    if opts.days:
        ctx.days = _days_ok(ctx, opts.days, "--day")
    _days_ok(ctx, opts.against_days, "--against-day")
    doc = _head(ctx, CHECK_SCHEMA)
    doc["tool"] = tool
    doc["options"] = opts.out()
    if tool == "load-and-mix":
        sec = tool_load_and_mix(ctx, opts)
    elif tool == "router":
        sec = tool_router(ctx, opts)
    elif tool == "measurement":
        look, _server, notes = choose_looks(ctx, opts.metric)
        doc["measure"] = look.out() if look else None
        doc["measure_notes"] = notes
        sec = tool_measurement(ctx, opts, look)
    else:
        sec = tool_compare(ctx, opts)
    doc[sec.name] = sec.out()
    folder = sp / CHECKS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{_next_number(folder)}-{tool}.json"
    own = f"{CHECKS_DIR}/{name}"
    _check_facts(doc, own, sp)
    out = folder / name
    raw = _write_json(out, doc)
    import hashlib
    digest = hashlib.sha256(raw).hexdigest()
    _event(ws, case, CHECK_EVENT, by=by, key=["check", own, digest],
           detail={"tool": tool, "file": str(out.relative_to(ws)),
                   "facts": len(doc[sec.name]["facts"]), "not_cited": len(doc["not_cited"]),
                   "options": doc["options"], "sha256": digest})
    return {"file": out, "doc": doc}


# --------------------------------------------------------------------------- #
# What the commands print
# --------------------------------------------------------------------------- #


def facts_lines(doc: Mapping[str, Any], sections: Iterable[str]) -> list[str]:
    out = []
    for name in sections:
        sec = doc.get(name) or {}
        out.append(f"{name.replace('_', ' ')}: {len(sec.get('facts') or [])} facts")
        for f in sec.get("facts") or []:
            out.append(f"  - {f['what']}: {f['value']}")
        for u in sec.get("not_known") or []:
            out.append(f"  - not known: {u['what']} ({u['why']})")
    if doc.get("not_cited"):
        out.append(f"{len(doc['not_cited'])} facts left out: their file does not hold them "
                   "(see not_cited)")
    return out


def measure_lines(doc: Mapping[str, Any]) -> list[str]:
    """What the check read, and why (doc["measure"], doc["measure_notes"])."""
    out = []
    m = doc.get("measure")
    if isinstance(m, Mapping):
        out.append(f"measure: {m['metric']} ({m['chosen']})")
    elif "measure" in doc:
        out.append("measure: none")
    for n in doc.get("measure_notes") or []:
        out.append(f"  - note: {n}")
    return out


def _cli_floor(ws: Path, args: Any) -> int:
    from ascender.cases import stages
    ws = Path(ws).resolve()
    try:
        res = floor(ws, args.case_id, by=args.by, metric=args.metric)
    except SurveyError as exc:
        raise stages.StageError(str(exc)) from None
    doc = res["doc"]
    print(f"Wrote the floor of finding {args.case_id}: {res['file'].relative_to(ws)}, and a "
          f"copy in {', '.join(res['copies'])}.")
    for line in measure_lines(doc):
        print(line)
    for line in facts_lines(doc, FLOOR_CHECKS):
        print(line)
    print("Put these facts in the plan's `## What we know`, then write where to look and why.")
    return 0


def _cli_check(ws: Path, args: Any) -> int:
    from ascender.cases import stages
    ws = Path(ws).resolve()
    try:
        opts = Options(metric=args.metric, label=args.label,
                       servers=_names(args.servers), against=_names(args.against),
                       hours=parse_hours(args.hours),
                       against_hours=parse_hours(args.against_hours),
                       days=list(args.day or []), against_days=list(args.against_day or []),
                       q=args.q)
        res = check(ws, args.case_id, args.tool, by=args.by, study=args.study, opts=opts)
    except SurveyError as exc:
        raise stages.StageError(str(exc)) from None
    doc = res["doc"]
    print(f"Wrote {res['file'].relative_to(ws)}.")
    for line in measure_lines(doc):
        print(line)
    for line in facts_lines(doc, [k for k in doc if isinstance(doc[k], Mapping)
                                  and "facts" in doc[k]]):
        print(line)
    return 0


def _names(values: Optional[Sequence[str]]) -> list[str]:
    return sorted({x.strip() for v in values or [] for x in str(v).split(",") if x.strip()})


def add_case_commands(cmd: Callable[..., Any]) -> None:
    """`ascender case floor` and `ascender case check`, made with the case
    commands' own maker (ascender/cases/run_cli.py), so a floor that
    refuses is recorded like any step's refusal."""
    p = cmd("floor", _cli_floor, "the floor: when it started, which servers, what changed, "
            "from saved data (writes floor.json; needs no go)")
    p.add_argument("--metric", default=None, help="the saved series to read (default: the "
                   "finding's goal, its flag, or a per-server latency)")
    p = cmd("check", _cli_check, "one toolbox check on saved data, as a file the study can "
            "cite (needs no go)", study=True)
    p.add_argument("--tool", required=True, choices=TOOLS)
    p.add_argument("--metric", default=None, help="the saved series (compare needs it)")
    p.add_argument("--label", default=None, help="load-and-mix: the sender or tier label")
    p.add_argument("--servers", action="append", metavar="POD,POD",
                   help="compare: these servers")
    p.add_argument("--against", action="append", metavar="POD,POD",
                   help="compare: against these servers (default: with --servers alone, the "
                   "other servers of their role; else the same servers)")
    p.add_argument("--hours", default=None, metavar="H-H",
                   help="compare: these hours, UTC (7-12 is 07:00 to 12:00)")
    p.add_argument("--against-hours", default=None, metavar="H-H",
                   help="compare: against these hours (default: with --hours and no "
                   "--against-day, the other hours; else the same hours)")
    p.add_argument("--day", action="append", metavar="YYYY-MM-DD",
                   help="the days to read (default: the flag days)")
    p.add_argument("--against-day", action="append", metavar="YYYY-MM-DD",
                   help="compare: against these days")
    p.add_argument("--q", type=float, default=None, help="the quantile of a histogram "
                   "(default 0.9)")
