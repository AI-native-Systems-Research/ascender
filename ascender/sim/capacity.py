"""Capacity questions on the pool twin (#209, phase 7).

Two changes are not a vLLM setting, a server count to a value, or a router
setting. sim_check names them (ascender/investigation/sim_check.py,
`capacity`), and the `blis` run takes them like any other change:

**Load xk.** Every window of the twin's traffic carries k times its
requests. A window's count is read back from its `trace_rate` as BLIS
makes it (ceil(trace_rate x 300)), times k, rounded to a whole request,
and written again with traffic.trace_rate, so the window gets exactly that
many. The size tables (prompt and output sizes) are kept as they are. With
no k the run tries LOADS (1.2, 1.5 and 2), each with BLIS's settle detector
(`--detectors settle`: it says whether the backlog of requests in the
system keeps growing, SETTLED, OVERLOADED or INCOMPLETE; inference-sim
v0.26.0 sim/saturation/settle.go). It is one run. The answer (limit) is the
first k where a goal the pool meets today is missed, or the twin
overloads.

**One server fewer, or more.** The instance run flags, one up or down
(change.apply). The run covers the busiest window of the problem's hours
only, with its warm-up: the 5-minute window with the most requests among
the traffic's problem windows (traffic.json `windows`, the ones not
warm-up), and the hour before it that the traffic holds (busiest, trim).

**Leads** (leads_for). A finding whose flags say servers sit idle (a
headroom entry of idle capacity, or a peer-group finding whose metric reads
low as idle) gets the lead "one server fewer"; a finding whose flags say
traffic grew (the workload shape alert: the request rate above its normal,
the median of the 7 days before) gets the lead "load xk". They are leads
only: they are offered in the finding's question, and the agent puts them
on the leads list if they fit. A flag never starts a run.

Reads files only. Runs nothing.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender.sim import traffic as TR

#: The settle detector's states (inference-sim v0.26.0 sim/saturation).
SETTLED, OVERLOADED, INCOMPLETE = "SETTLED", "OVERLOADED", "INCOMPLETE"
DETECTOR = "settle"
#: The run flag that turns the detector on.
DETECTOR_FLAGS = {"--detectors": DETECTOR}
#: The headroom entries that measure idle servers (pods' worth of idle
#: capacity): detectors/headroom/opportunities/prefill_kv_imbalance.py
#: ENTRY_ID, with the role whose servers it finds idle.
IDLE_HEADROOM = {"HL-002-prefill-kv-imbalance": "prefill"}
#: A peer-group metric whose low side means idle (detectors/peer_group/
#: config/metrics.yaml `direction`).
IDLE_DIRECTION = "lower_is_idle"
#: The shape alert's request rate numbers (ascender/shape.py DIMENSIONS).
RATE_DIMENSIONS = ("request_rate_mean", "request_rate_peak")
_ROLE = re.compile(r"\b(prefill|decode)\b")


class CapacityError(ValueError):
    """The capacity change can't be made; the message says why."""


def _head(text: str) -> str:
    return "".join(line + "\n" for line in text.splitlines() if line.startswith("#"))


def _windows(doc: Any) -> list[dict[str, Any]]:
    try:
        ws = doc["clients"][0]["lifecycle"]["windows"]
    except (KeyError, IndexError, TypeError):
        raise CapacityError(f"{TR.TRAFFIC} has no client with lifecycle windows") from None
    if not isinstance(ws, list) or not ws:
        raise CapacityError(f"{TR.TRAFFIC} has no lifecycle windows")
    return ws


def window_count(w: Mapping[str, Any]) -> int:
    """The requests BLIS makes in one window: ceil(trace_rate x seconds)."""
    secs = (int(w["end_us"]) - int(w["start_us"])) / 1e6
    if abs(secs - TR.WINDOW_S) > 1e-6:
        raise CapacityError(f"a window of {TR.TRAFFIC} is {secs:g} s long, not {TR.WINDOW_S} s")
    rate = float(w.get("trace_rate") or 0)
    return max(math.ceil(rate * secs - 1e-9), 0)


def _load(text: str) -> dict[str, Any]:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise CapacityError(f"{TR.TRAFFIC} can't be read: {' '.join(str(e).split())}") from None
    if not isinstance(doc, dict):
        raise CapacityError(f"{TR.TRAFFIC} is not a workload spec")
    return doc


def _dump(doc: Mapping[str, Any], head: str) -> str:
    bad = TR.problems(doc)
    if bad:
        raise CapacityError("the changed traffic would not load in BLIS: " + "; ".join(bad))
    return head + yaml.safe_dump(dict(doc), sort_keys=False)


def scale(text: str, k: float) -> tuple[str, dict[str, Any]]:
    """The traffic with every window's requests times k, rounded to whole
    requests (the size tables kept): (the new traffic.yaml, {"k", "before",
    "after", "windows"}, the request counts in all)."""
    if not isinstance(k, (int, float)) or isinstance(k, bool) or not k > 0 \
            or not math.isfinite(k):
        raise CapacityError(f"k must be a number above 0, not {k!r}")
    doc = _load(text)
    before = after = 0
    wins = _windows(doc)
    for w in wins:
        n = window_count(w)
        m = int(math.floor(n * k + 0.5))
        w["trace_rate"] = TR.trace_rate(m)
        before += n
        after += m
    head = _head(text) + (f"# Load x{k:g} (#209, phase 7): every window's requests times "
                          f"{k:g}, rounded to whole requests; the sizes kept.\n")
    return _dump(doc, head), {"k": k, "before": before, "after": after, "windows": len(wins)}


def busiest(record: Mapping[str, Any]) -> dict[str, Any]:
    """The busiest of the traffic's problem windows, and the hour before it
    that the traffic holds (its warm-up): {"start", "end" (HH:MM),
    "requests", "start_us", "end_us", "from_us", "from", "kept_windows",
    "kept_requests", "how"}. The first window wins a tie."""
    day = str(record.get("day") or "")
    span = record.get("span") or {}
    rows = [r for r in record.get("windows") or [] if isinstance(r, Mapping)]
    try:
        t0 = TR._at(day, str(span.get("start")))
        timed = [(TR._at(day, str(r["start"])), r) for r in rows]
    except (KeyError, TR.TrafficError) as e:
        raise CapacityError(f"traffic.json's windows can't be read: {e}") from None
    problem = [(s, r) for s, r in timed if not r.get("warm_up")
               and isinstance(r.get("requests"), int)]
    if not problem:
        raise CapacityError("traffic.json has no problem window with a request count")
    s, top = max(problem, key=lambda x: (x[1]["requests"], -x[0]))
    frm = s - TR.WARMUP_S
    kept = [(t, r) for t, r in timed if frm <= t <= s]
    first = min(t for t, _r in kept)
    return {"start": str(top["start"]), "end": TR._hhmm(s + TR.WINDOW_S),
            "requests": int(top["requests"]),
            "start_us": int((s - t0) * 1_000_000),
            "end_us": int((s + TR.WINDOW_S - t0) * 1_000_000),
            "from_us": int((first - t0) * 1_000_000), "from": TR._hhmm(first),
            "warm_up_windows": len(kept) - 1,
            "kept_requests": sum(int(r.get("requests") or 0) for _t, r in kept),
            "how": ("the 5-minute window with the most requests among the problem's windows "
                    "(traffic.json), the first on a tie, with the hour before it that the "
                    "traffic holds as its warm-up")}


def trim(text: str, from_us: int, to_us: int) -> tuple[str, int]:
    """The traffic with only the windows inside [from_us, to_us): (the new
    traffic.yaml, the requests in it)."""
    doc = _load(text)
    wins = _windows(doc)
    keep = [w for w in wins if int(w["start_us"]) >= from_us and int(w["end_us"]) <= to_us]
    if not keep:
        raise CapacityError(f"{TR.TRAFFIC} has no window between {from_us} and {to_us} us")
    doc["clients"][0]["lifecycle"]["windows"] = keep
    head = _head(text) + ("# The busiest window only, with its warm-up (#209, phase 7: one "
                          "server fewer or more).\n")
    return _dump(doc, head), sum(window_count(w) for w in keep)


# --------------------------------------------------------------------------- #
# The settle detector
# --------------------------------------------------------------------------- #


def verdict_of(doc: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The settle detector's verdict in a Result (`reports.saturation`:
    `final.settle` and `detail`), or None when the Result has none."""
    sat = ((doc.get("reports") or {}).get("saturation")
           if isinstance(doc.get("reports"), Mapping) else None)
    if not isinstance(sat, Mapping):
        return None
    final = sat.get("final") if isinstance(sat.get("final"), Mapping) else {}
    detail = sat.get("detail") if isinstance(sat.get("detail"), Mapping) else {}
    state = final.get(DETECTOR) or detail.get("state")
    if not state:
        return None
    out = {"state": str(state), "reason": detail.get("reason")}
    for k in ("growth_requests", "p_value", "mean_in_system", "completions"):
        if k in detail:
            out[k] = detail[k]
    return out


def settle(verdicts: Sequence[Optional[Mapping[str, Any]]]) -> dict[str, Any]:
    """The seeds' verdicts of one run: {"states": {state: seeds},
    "overloaded": "yes" (more than half the seeds) | "some" | "no" |
    "not known" (a seed with no verdict), "reasons"}."""
    states: dict[str, int] = {}
    for v in verdicts:
        s = (v or {}).get("state") or "none"
        states[s] = states.get(s, 0) + 1
    over = states.get(OVERLOADED, 0)
    n = len(verdicts)
    if n and over * 2 > n:
        word = "yes"
    elif over:
        word = "some"
    elif n and "none" not in states:
        word = "no"
    else:
        word = "not known"
    return {"states": states, "overloaded": word,
            "reasons": sorted({str(v["reason"]) for v in verdicts
                               if v and v.get("state") == OVERLOADED and v.get("reason")})}


def limit(before: Mapping[str, Any], points: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The first k where a goal the pool meets today is missed, or the twin
    overloads (more than half the seeds OVERLOADED).

    `before` is the before run's settle summary; each point is {"value": k,
    "goals": compare.build's goals, "settle": its settle summary}, in the
    order of k. A goal already missed at today's load is listed apart
    (`missed_today`): it can't mark a limit. Never raises."""
    pts = sorted(points, key=lambda p: float(p["value"]))
    today = {}
    for p in pts:
        for g in p.get("goals") or []:
            if g.get("known") and g.get("result_before") and g.get("id") not in today:
                today[g["id"]] = g["result_before"]
    missed_today = sorted(gid for gid, r in today.items() if r == "missed")
    per_goal: dict[str, Any] = {gid: None for gid, r in today.items() if r == "met"}
    first = None
    rows = []
    for p in pts:
        k = p["value"]
        newly = [g["id"] for g in p.get("goals") or [] if g.get("known")
                 and g.get("id") in per_goal and g.get("result_after") == "missed"]
        for gid in newly:
            if per_goal[gid] is None:
                per_goal[gid] = k
        over = (p.get("settle") or {}).get("overloaded")
        rows.append({"k": k, "goals_missed": newly, "overloaded": over})
        if first is None and (newly or over == "yes"):
            first = {"k": k, "goals_missed": newly, "overloaded": over == "yes"}
    out: dict[str, Any] = {
        "k": first["k"] if first else None, "first": first, "by_k": rows,
        "goals": per_goal, "missed_today": missed_today,
        "overloaded_today": (before or {}).get("overloaded"),
        "how": ("the first k where a goal the pool meets at today's load is missed (its median "
                "over the seeds), or the twin overloads (more than half the seeds' settle "
                "verdicts OVERLOADED); goals missed at today's load already are listed apart")}
    ks = ", ".join(f"{p['value']:g}" for p in pts)
    if first:
        why = []
        if first["goals_missed"]:
            why.append("goal " + ", ".join(map(str, first["goals_missed"])) + " is missed")
        if first["overloaded"]:
            why.append("the twin overloads (BLIS's settle detector)")
        out["words"] = f"the limit is at load x{first['k']:g}: " + " and ".join(why)
    else:
        out["words"] = (f"no limit up to load x{pts[-1]['value']:g} (tried k = {ks}): every goal "
                        "met today is still met, and the twin does not overload"
                        if pts else "no load was tried")
    if missed_today:
        out["words"] += ("; already missed at today's load: goal " + ", ".join(missed_today))
    if (before or {}).get("overloaded") == "yes":
        out["words"] += "; the twin is overloaded at today's load already"
    return out


# --------------------------------------------------------------------------- #
# Leads
# --------------------------------------------------------------------------- #


def _role(*texts: Any) -> Optional[str]:
    for t in texts:
        m = _ROLE.search(str(t or "").lower())
        if m:
            return m.group(1)
    return None


def _grew(ws: Path, sig: Mapping[str, Any]) -> bool:
    """Whether a shape signal's request rate went up: its value above its
    normal on the last day the finding saw it (signals/<day>.json)."""
    from ascender import signals as S
    try:
        doc = S.read(Path(ws), str(sig.get("last_seen") or ""))
    except (OSError, ValueError):
        return False
    for s in (doc or {}).get("signals") or []:
        if isinstance(s, Mapping) and s.get("fingerprint") == sig.get("fingerprint"):
            v, n = s.get("value"), s.get("normal")
            return isinstance(v, (int, float)) and isinstance(n, (int, float)) and v > n
    return False


def leads_for(ws: Path, case: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The capacity leads the finding's flags point to (module doc,
    "Leads"), each in the leads list's fields, open. [] when none."""
    out: list[dict[str, Any]] = []
    idle: list[tuple[Optional[str], str]] = []
    grew: list[str] = []
    for sig in case.get("signals") or []:
        key = sig.get("key") or {}
        src = sig.get("source") or key.get("source")
        title = str(sig.get("title") or sig.get("what") or key.get("entry") or src)
        if src == "headroom" and str(key.get("entry")) in IDLE_HEADROOM:
            idle.append((IDLE_HEADROOM[str(key["entry"])], f"the headroom flag {title}"))
        elif src == "peer_group" and key.get("direction") == IDLE_DIRECTION:
            idle.append((_role(key.get("group"), title), f"the peer-group flag {title}"))
        elif src == "shape" and key.get("dimension") in RATE_DIMENSIONS and _grew(ws, sig):
            grew.append(f"the workload shape flag {title}")
    for role in dict.fromkeys(r for r, _saw in idle):
        saw = "; ".join(s for r, s in idle if r == role)
        setting = f"one {role + ' ' if role else ''}server fewer"
        out.append({
            "look": f"{setting}, on the pool twin",
            "shows": (f"whether the pool still meets its goals in its busiest window with "
                      f"{setting}: if it does, that server is not needed then"),
            "uses": "the pool twin and its traffic (a BLIS run)", "cost": "simulator",
            "likely": "medium", "saw": f"servers sit idle: {saw}", "kind": "hardware",
            "state": "open", "setting": setting})
    if grew:
        out.append({
            "look": "the pool under more traffic (load xk), on the pool twin",
            "shows": ("the first load (k = 1.2, 1.5, 2) at which a goal the pool meets today is "
                      "missed, or the pool overloads"),
            "uses": "the pool twin and its traffic (a BLIS run)", "cost": "simulator",
            "likely": "medium", "saw": "traffic grew: " + "; ".join(grew), "kind": "traffic",
            "state": "open", "setting": "load"})
    return out


def leads_words(leads: Sequence[Mapping[str, Any]]) -> str:
    """The leads as one sentence for the finding's question, or ""."""
    if not leads:
        return ""
    parts = [f"\"{x['setting']}\" ({x['kind']}; {x['saw']})" for x in leads]
    return ("Its flags point to capacity leads for the simulator: " + "; ".join(parts)
            + ". They are leads only and start nothing: put one on the leads list (with that "
              "`setting` and `cost: simulator`) if it fits the question.")
