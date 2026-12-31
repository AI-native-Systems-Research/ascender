"""Room at peak: could each role of a pool lose one server at its busiest time?

"One server fewer" is worth testing on the pool twin only when a whole role
has spare room at its busiest time (#404). This check says so for each role,
from one stored day: `room`, `no room` or `can't tell`, with the numbers and
the stored files behind it. It is a filter for what is worth testing. The
twin run still decides whether the goals hold with one server fewer.

Offline, from the stored snapshot only. It asks Prometheus nothing and
writes nothing.

**Roles.** A pool whose servers carry the role `prefill` or `decode` (the
role label, else the pod name: goals.server_role) is judged per role. A pool
with no prefill/decode split is judged as one role, `all`. Servers of any
other role in a split pool are left out, and the pool's notes say so.

**The busiest time.** Per role, the stretch of `window` (5 minutes, the
length of the window the twin runs for "one server fewer",
ascender/sim/traffic.py day_peak) with the most requests running on the
role's servers (`vllm:num_requests_running`, summed). The answer names it.

**What it looks at,** in that window, with N the most servers of the role
that reported at one time:

    load per server     the requests running per server, as if the role had
                        N - 1 servers (the mean over the servers reporting,
                        times N / (N - 1)), at its highest step. Room needs
                        it at or under `load_max` times the most requests
                        one server of the role ran at one time that day:
                        what a server was seen to carry is the only limit
                        the stored data shows.
    KV cache use        `vllm:kv_cache_usage_perc` per server the same way:
                        losing a server loses its cache space for good. Room
                        needs it at or under `kv_max`.
    capacity waiting    requests waiting for capacity
                        (`vllm:num_requests_waiting_by_reason{reason=
                        "capacity"}`, summed over the role's servers). Room
                        needs at most `waiting_max` at every step.
    preemptions         `vllm:num_preemptions_total`, its increase over the
                        window on the role's servers. Room needs at most
                        `preemptions_max`.
    latency goals       the pool's time goals in the day's goal check
                        (verdict/goals.json): each judged in the busiest
                        hour where the goal check did, else over the day.
                        Room needs every one met. A pool with no latency
                        goal can't tell.

The answer: `no room` when one of these is over its level, or when the role
has one server (it can never lose it). Else `can't tell` when one of them
could not be read, also for only some of the role's servers (a missing
input is never room), or when fewer than
`min_read` of the window's steps were read. Else `room`.

**Settings,** the `room:` section of the workspace's `windows.yaml` (the
owner's file; Ascender never writes it), like its `busy:` section. All
optional:

    room:
      defaults:
        window: 5m
        load_max: 0.8
        kv_max: 0.8
        waiting_max: 0
        preemptions_max: 0
        min_read: 0.9
      pools:
        pool-a: {kv_max: 0.7}

The levels are hand-picked, pending research (backlog, "Open research: the
right time windows"). Each answer carries the settings it used, and the
settings page shows them.

Same input, same output: no clock time, sorted output.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

import yaml

from ascender import steps as st
from ascender import windows as wr
from detectors.core import scope

SCHEMA = "room/1"
CONFIG = "windows.yaml"
SECTION = "room"
ROOM, NO_ROOM, CANT_TELL = "room", "no room", "can't tell"
ANSWERS = (ROOM, NO_ROOM, CANT_TELL)
#: The role of a pool with no prefill/decode split.
ALL = "all"
SPLIT = ("prefill", "decode")

RUNNING = "vllm:num_requests_running"
KV = "vllm:kv_cache_usage_perc"
WAITING = "vllm:num_requests_waiting_by_reason"
WAITING_REASON = "capacity"
PREEMPT = "vllm:num_preemptions_total"
STEPS = st.STEPS
_ROUND = 4

DEFAULTS: dict[str, Any] = {"window": "5m", "load_max": 0.8, "kv_max": 0.8,
                            "waiting_max": 0, "preemptions_max": 0, "min_read": 0.9}


class RoomError(ValueError):
    pass


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), _ROUND)


# --------------------------------------------------------------------------- #
# Settings (windows.yaml, the room: section)
# --------------------------------------------------------------------------- #


def _share(v: Any, where: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 1:
        raise RoomError(f"{where}: a share above 0 and at most 1, like 0.8")
    return float(v)


def _count(v: Any, where: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not v >= 0 \
            or math.isinf(v):
        raise RoomError(f"{where}: a number, 0 or more")
    return float(v)


def _window_s(v: Any, where: str) -> int:
    m = wr._LENGTH.match(str(v)) if not isinstance(v, bool) else None
    s = int(m.group(1)) * wr._UNIT_S[m.group(2)] if m else None
    if s is None or s <= 0 or s % wr.STEP_S or s > wr.DAY_S:
        raise RoomError(f"{where}: a length like 5m or 1h, a whole number of {wr.STEP_S} s "
                        f"steps up to 1 day, not {v!r}")
    return s


def _check(where: str, raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise RoomError(f"{where}: a mapping of settings")
    for k in raw:
        if str(k) not in DEFAULTS:
            raise RoomError(f"{where}.{k}: not a setting (one of {', '.join(sorted(DEFAULTS))})")
    return {str(k): v for k, v in raw.items()}


def _normal(where: str, s: Mapping[str, Any]) -> dict[str, Any]:
    out = {"window": str(s["window"]), "window_s": _window_s(s["window"], f"{where}.window"),
           "min_read": _share(s["min_read"], f"{where}.min_read")}
    for k in ("load_max", "kv_max"):
        out[k] = _share(s[k], f"{where}.{k}")
    for k in ("waiting_max", "preemptions_max"):
        out[k] = _count(s[k], f"{where}.{k}")
    return out


def settings_doc(doc: Any, name: str = CONFIG) -> dict[str, Any]:
    """{"defaults": {...}, "pools": {pool: {...}}} from a windows.yaml's
    content (its other sections are not this check's)."""
    if doc is None:
        doc = {}
    if not isinstance(doc, Mapping):
        raise RoomError(f"{name} must be a mapping")
    sec = doc.get(SECTION) or {}
    if not isinstance(sec, Mapping):
        raise RoomError(f"{name}: {SECTION}: must be a mapping (defaults:, pools:)")
    unknown = sorted(set(map(str, sec)) - {"defaults", "pools"})
    if unknown:
        raise RoomError(f"{name}: {SECTION}.{unknown[0]}: not a part (defaults or pools)")
    pools = sec.get("pools") or {}
    if not isinstance(pools, Mapping):
        raise RoomError(f"{name}: {SECTION}.pools must be a mapping of pool id to its settings")
    where = f"{name}: {SECTION}"
    base = dict(DEFAULTS, **_check(f"{where}.defaults", sec.get("defaults")))
    out = {"defaults": _normal(f"{where}.defaults", base), "pools": {}}
    for pid, raw in sorted(pools.items(), key=lambda kv: str(kv[0])):
        mine = dict(base, **_check(f"{where}.pools.{pid}", raw))
        out["pools"][str(pid)] = _normal(f"{where}.pools.{pid}", mine)
    return out


def load_config(workspace: Path, path: Optional[Path] = None
                ) -> tuple[dict[str, Any], Optional[str]]:
    """(settings, sha256 of the file or None). No file: the defaults."""
    p = Path(path) if path is not None else Path(workspace) / CONFIG
    if not p.is_file():
        return settings_doc({}), None
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise RoomError(f"{p.name} is not YAML: {str(exc).splitlines()[0]}") from None
    return settings_doc(doc, p.name), hashlib.sha256(p.read_bytes()).hexdigest()


def pool_settings(config: Mapping[str, Any], pool_id: str) -> dict[str, Any]:
    return dict((config.get("pools") or {}).get(pool_id) or config["defaults"])


# --------------------------------------------------------------------------- #
# Reading the day
# --------------------------------------------------------------------------- #


def _text(day: str, i: int) -> str:
    return f"{day} {st.at(i)[:5]}"


def busiest(load: Sequence[Optional[float]], length: int) -> int:
    """The first step of the `length` steps with the most load (the
    earliest on a tie). A step not read counts 0."""
    vals = [v or 0.0 for v in load]
    length = max(1, min(length, len(vals)))
    run = sum(vals[:length])
    best, best_i = run, 0
    for i in range(1, len(vals) - length + 1):
        run += vals[i + length - 1] - vals[i - 1]
        if run > best + 1e-9:
            best, best_i = run, i
    return best_i


def _latency_goals(ws: Path, day: str, pool_id: str
                   ) -> tuple[list[dict[str, Any]], Optional[str]]:
    """([{id, result, where}] for the pool's time goals, why not known)."""
    from ascender import goals
    p = goals.path_for(ws, day)
    if not p.is_file():
        return [], f"the day has no goal check (snapshots/{day}/verdict/{goals.FILE})"
    doc = json.loads(p.read_text(encoding="utf-8"))
    rows = ((doc.get("pools") or {}).get(pool_id) or {}).get("goals") or []
    out = []
    for row in rows:
        m, _why = goals.parse_measure(row)
        if m is None or m.kind not in ("histogram", "epp_histogram") or not m.seconds:
            continue
        peak = (row.get("sets") or {}).get("peak") or {}
        if peak.get("result") in ("met", "missed"):
            out.append({"id": row.get("id"), "result": peak["result"],
                        "where": "the busiest hour"})
        else:
            out.append({"id": row.get("id"), "result": row.get("result") or "not known",
                        "where": "the day",
                        **({"why": row.get("why")} if row.get("why") else {})})
    if not out:
        return [], "the pool has no latency goal in objective.yaml"
    return out, None


def _role_answer(role: str, pods: Sequence[str], day: str, s: Mapping[str, Any], *,
                 running: st.StepTable, kv: st.StepTable, waiting: st.StepTable,
                 preempt: st.CounterTable, goal_rows: Sequence[Mapping[str, Any]],
                 goals_why: Optional[str]) -> dict[str, Any]:
    length = s["window_s"] // wr.STEP_S
    run_rows = [running.groups[(p,)] for p in pods]
    load = [sum(r[i] for r in run_rows if r[i] is not None)
            if any(r[i] is not None for r in run_rows) else None for i in range(STEPS)]
    start = busiest(load, length)
    idx = range(start, min(STEPS, start + length))
    out: dict[str, Any] = {"window": {"start_text": _text(day, start),
                                      "end_text": _text(day, idx[-1] + 1)
                                      if idx[-1] + 1 < STEPS else f"{day} 24:00",
                                      "length": s["window"], "by": f"{RUNNING}, summed"}}
    counts = [sum(1 for r in run_rows if r[i] is not None) for i in idx]
    n = max(counts, default=0)
    read = sum(1 for c in counts if c)
    out["servers"] = n
    out["steps"] = {"in_window": len(idx), "read": read}
    no: list[str] = []
    unknown: list[str] = []
    nums: dict[str, Any] = {}
    if n <= 1:
        no.append(f"the role has {n} server{'' if n == 1 else 's'} at its busiest time; it "
                  "can't lose one")
    if read < s["min_read"] * len(idx):
        unknown.append(f"only {read} of the window's {len(idx)} steps were read (at least "
                       f"{s['min_read']:g} of them must be)")
    fewer = n / (n - 1) if n > 1 else None

    def per_server_max(rows: Sequence[Sequence[Optional[float]]]) -> Optional[float]:
        best = None
        for i in idx:
            vals = [r[i] for r in rows if r[i] is not None]
            if vals:
                v = sum(vals) / len(vals)
                best = v if best is None else max(best, v)
        return best

    #: The servers of the role that ran in the window. One with no reading of
    #: an input could be the one that carries the load, so the input is not
    #: known: the others' numbers alone read too low.
    there = [p for p, r in zip(pods, run_rows) if any(r[i] is not None for i in idx)]

    def not_read(what: str, seen: Iterable[str]) -> None:
        got = set(seen)
        out_of = [p for p in there if p not in got]
        if out_of:
            unknown.append(f"{what} not read for {len(out_of)} of the role's {len(there)} "
                           f"servers in the window: {', '.join(out_of[:5])}"
                           + (f" and {len(out_of) - 5} more" if len(out_of) > 5 else ""))

    # load per server
    now = per_server_max(run_rows)
    top = max((v for r in run_rows for v in r if v is not None), default=None)
    if now is None or top is None:
        unknown.append(f"no {RUNNING} reading in the window")
    else:
        limit = s["load_max"] * top
        after = now * fewer if fewer else None
        nums["load_per_server"] = {"now": _r(now), "one_fewer": _r(after),
                                   "most_one_server_ran": _r(top), "limit": _r(limit)}
        if after is not None and after > limit + 1e-9:
            no.append(f"{after:.1f} requests running per server with one fewer, over "
                      f"{s['load_max']:g} of the most one server ran ({top:g})")

    # KV cache use
    if not kv.known:
        unknown.append(f"KV cache use not read: {kv.why}")
    else:
        rows = [kv.groups[(p,)] for p in pods if (p,) in kv.groups]
        now = per_server_max(rows)
        if now is None:
            unknown.append(f"no {KV} reading for the role's servers in the window")
        else:
            not_read("KV cache use", (p for p in pods if (p,) in kv.groups
                                      and any(kv.groups[(p,)][i] is not None for i in idx)))
            after = now * fewer if fewer else None
            nums["kv_cache_use"] = {"now": _r(now), "one_fewer": _r(after),
                                    "limit": s["kv_max"]}
            if after is not None and after > s["kv_max"] + 1e-9:
                no.append(f"KV cache use {after:.0%} per server with one fewer, over "
                          f"{s['kv_max']:.0%}")

    # requests waiting for capacity
    if not waiting.known:
        unknown.append(f"capacity waiting not read: {waiting.why}")
    else:
        rows = [waiting.groups[(p,)] for p in pods if (p,) in waiting.groups]
        vals = [sum(r[i] for r in rows if r[i] is not None) for i in idx
                if any(r[i] is not None for r in rows)]
        if not vals:
            unknown.append("no capacity waiting reading for the role's servers in the window")
        else:
            not_read("capacity waiting", (
                p for p in pods if (p,) in waiting.groups
                and any(waiting.groups[(p,)][i] is not None for i in idx)))
            most = max(vals)
            nums["capacity_waiting"] = {"most": _r(most), "limit": s["waiting_max"]}
            if most > s["waiting_max"] + 1e-9:
                no.append(f"up to {most:g} requests waited for capacity in the window")

    # preemptions
    if not preempt.known:
        unknown.append(f"preemptions not read: {preempt.why}")
    else:
        rows = [preempt.groups[(p,)] for p in pods if (p,) in preempt.groups]
        vals = [r.known(i) for r in rows for i in idx]
        got = [v for v in vals if v is not None]
        if not got:
            unknown.append("no preemption reading for the role's servers in the window")
        else:
            not_read("preemptions", (
                p for p in pods if (p,) in preempt.groups
                and any(preempt.groups[(p,)].known(i) is not None for i in idx)))
            total = sum(got)
            nums["preemptions"] = {"count": _r(total), "limit": s["preemptions_max"]}
            if total > s["preemptions_max"] + 1e-9:
                no.append(f"{total:g} preemptions in the window")

    # latency goals
    if goals_why is not None:
        unknown.append(goals_why)
    else:
        nums["latency_goals"] = [dict(g) for g in goal_rows]
        missed = [g for g in goal_rows if g["result"] == "missed"]
        open_ = [g for g in goal_rows if g["result"] not in ("met", "missed")]
        if missed:
            no.append("latency goal missed: " + ", ".join(
                f"{g['id']} (in {g['where']})" for g in missed))
        if open_:
            unknown.append("latency goal not known: " + ", ".join(
                f"{g['id']}" + (f" ({g['why']})" if g.get("why") else "") for g in open_))

    out["numbers"] = nums
    if no:
        out["answer"], out["why"] = NO_ROOM, no
        if unknown:
            out["also_not_read"] = unknown
    elif unknown:
        out["answer"], out["why"] = CANT_TELL, unknown
    else:
        out["answer"] = ROOM
        out["why"] = [f"every level met at the role's busiest {s['window']} with "
                      f"{n - 1} servers instead of {n}"]
    return out


def find_pool(ws: Path, cluster: scope.Cluster, pool_id: str, day: str, *,
              settings: Mapping[str, Any], views: Mapping[str, Any],
              series: wr.Series) -> dict[str, Any]:
    """One pool's roles on one day: {"roles": {role: answer}, ...}."""
    from ascender import goals
    ws = Path(ws)
    view = views[pool_id]
    pool = cluster.pool(pool_id)
    s = dict(settings)
    shown = {k: v for k, v in s.items() if k != "window_s"}
    out: dict[str, Any] = {"settings": shown, "roles": {}}
    files = []
    for metric in (RUNNING, KV, WAITING, PREEMPT):
        if series.files(st.folder(metric)):
            files.append(f"snapshots/{day}/series/{st.folder(metric)}")
    if goals.path_for(ws, day).is_file():
        files.append(f"snapshots/{day}/verdict/{goals.FILE}")
    if (ws / CONFIG).is_file():
        files.append(CONFIG)
    out["files"] = files
    if view.shared_namespace and not view.server_label:
        out["why"] = ("the pool shares its namespace and the day's snapshot names no server "
                      "label for it, so its servers cannot be told apart")
        return out

    def keep(lab: Mapping[str, str]) -> bool:
        return bool(lab.get("pod")) and goals._in_pool(lab, view)

    def keep_cap(lab: Mapping[str, str]) -> bool:
        return lab.get("reason") == WAITING_REASON and keep(lab)
    by = ("pod",)
    running = st.gauge_steps(series, RUNNING, day, by=by, keep=keep, how="sum")
    if not running.known:
        out["why"] = f"no servers read that day: {running.why}"
        return out
    kv = st.gauge_steps(series, KV, day, by=by, keep=keep, how="mean")
    waiting = st.gauge_steps(series, WAITING, day, by=by, keep=keep_cap, how="sum")
    preempt = st.counter_steps(series, PREEMPT, day, by=by, keep=keep)
    roles: dict[str, str] = {}
    for sp in running.series:
        if sp.first is not None:
            roles.setdefault(sp.group[0], goals.server_role(sp.labels, pool.role_label)[0])
    split = any(r in SPLIT for r in roles.values())
    by_role: dict[str, list[str]] = {}
    other = []
    for pod, role in sorted(roles.items()):
        if not split:
            by_role.setdefault(ALL, []).append(pod)
        elif role in SPLIT:
            by_role.setdefault(role, []).append(pod)
        else:
            other.append(pod)
    if other:
        out["notes"] = [f"{len(other)} server{'' if len(other) == 1 else 's'} of neither "
                        f"prefill nor decode left out: {', '.join(other[:5])}"
                        + (f" and {len(other) - 5} more" if len(other) > 5 else "")]
    goal_rows, goals_why = _latency_goals(ws, day, pool_id)
    for role in sorted(by_role):
        out["roles"][role] = _role_answer(role, by_role[role], day, s, running=running, kv=kv,
                                          waiting=waiting, preempt=preempt,
                                          goal_rows=goal_rows, goals_why=goals_why)
    return out


def find_day(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None,
             config: Optional[Mapping[str, Any]] = None, digest: Optional[str] = None,
             pools: Optional[Iterable[str]] = None) -> dict[str, Any]:
    """Every pool's roles on one day (or the `pools` named). Writes nothing."""
    from ascender import goals
    ws = Path(workspace).resolve()
    if not (ws / "snapshots" / snap_id).is_dir():
        raise RoomError(f"no stored day {snap_id} (snapshots/{snap_id})")
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    if config is None:
        config, digest = load_config(ws)
    views = goals.pool_views(ws, snap_id, cluster)
    series = wr.Series(ws / "snapshots" / snap_id)
    doc: dict[str, Any] = {"schema": SCHEMA, "snapshot_id": snap_id,
                           "cluster_id": cluster.cluster_id,
                           "config": {"file": CONFIG, "sha256": digest}, "pools": {}}
    want = set(pools) if pools is not None else None
    for pool in cluster.pools:
        if want is not None and pool.id not in want:
            continue
        try:
            doc["pools"][pool.id] = find_pool(ws, cluster, pool.id, snap_id,
                                              settings=pool_settings(config, pool.id),
                                              views=views, series=series)
        except (OSError, ValueError, KeyError) as exc:
            doc["pools"][pool.id] = {"roles": {}, "why": f"could not be read: "
                                                         f"{type(exc).__name__}: {exc}"}
        series._cache.clear()
    return doc


def role_words(role: str, a: Mapping[str, Any]) -> str:
    """One role's answer in words."""
    who = "all servers" if role == ALL else f"{role} servers"
    w = a.get("window") or {}
    when = f"{w.get('start_text')}-{(w.get('end_text') or '')[-5:]} UTC"
    return f"{who} ({a.get('servers')}): {a.get('answer')} at {when}: " + "; ".join(
        a.get("why") or [])


def lines(doc: Mapping[str, Any]) -> list[str]:
    out = []
    for pid, p in sorted((doc.get("pools") or {}).items()):
        if not p.get("roles"):
            out.append(f"{pid}: {CANT_TELL}: {p.get('why') or 'no servers read'}")
            continue
        for role, a in sorted(p["roles"].items()):
            out.append(f"{pid} {role_words(role, a)}")
        for n in p.get("notes") or []:
            out.append(f"{pid}: note: {n}")
    return out


# --------------------------------------------------------------------------- #
# ascender room
# --------------------------------------------------------------------------- #


def _cmd(args: argparse.Namespace) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        cluster = scope.load_cluster(ws / "cluster.yaml")
        if args.pool and args.pool not in cluster.pool_ids():
            print(f"STOPPED: pool {args.pool!r} is not in cluster.yaml")
            return 1
        doc = find_day(ws, args.day, cluster=cluster,
                       pools=[args.pool] if args.pool else None)
    except (RoomError, scope.ScopeError, OSError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    if args.json:
        print(json.dumps(doc, indent=1, sort_keys=True))
        return 0
    print(f"Room at peak for {args.day} (could each role lose one server at its busiest "
          "time? Read from the stored day; nothing is sent or written):")
    for line in lines(doc):
        print(f"  {line}")
    print(f"  Levels: the {SECTION}: section of {CONFIG} (defaults when it has none). Only "
          "`room` leads to \"one server fewer\", and that lead starts nothing.")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("room", help="could each role of a pool lose one server at its busiest "
                                    "time? room, no room or can't tell (offline, read only)")
    p.add_argument("--workspace", default=None)
    p.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    p.add_argument("--pool", default=None, help="this pool only")
    p.add_argument("--json", action="store_true", help="the whole answer as JSON")
    p.set_defaults(func=_cmd)
