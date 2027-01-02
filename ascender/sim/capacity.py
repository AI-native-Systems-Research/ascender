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
overloads. A k where the twin can't tell (the settle detector INCOMPLETE or
split, a goal with no value, more requests left unfinished) is not taken as
fine, and overload marks no limit when the twin is overloaded at today's
load already (limit).

**One server fewer, or more.** The instance run flags, one up or down
(change.apply). The run covers one window, with its warm-up hour: the day's
busiest 5-minute window, whose traffic traffic.day_peak builds from the
saved series (busiest then reads it from that traffic's record). When the
whole day can't be read, it is the window with the most requests among the
twin's traffic's problem windows (traffic.json `windows`, the ones not
warm-up), with the hour before it that the traffic holds (busiest, trim),
and the answer says the day's peak was not run.

**Leads** (leads_for). "One server fewer" is offered only for a role that
has spare room at its busiest time (ascender/room.py, #404): the room check
on the newest day of the finding's idle flags (a headroom entry of idle
capacity) answers `room` for it. The lead names that role ("one prefill
server fewer", "one decode server fewer", or "one server fewer" in a pool
with no prefill/decode split). A pool whose waste goal keeps servers
spare (objective.yaml `keep_spare`, #492) gets a lead that keeps them: with
1 kept, "two decode servers fewer", so a run that holds says one server can
go and one still stays spare. No lead removes a server kept spare, and
there is none when the role has no server more than it keeps (spare_kept).
A pool whose waste goal says `servers: fixed` (#491) gets no "one server
fewer" lead at all: its number of servers may not change (servers_fixed),
and the finding's question says so (fixed_words).
An idle flag alone is no such lead: uneven
load is not spare room, and the role may need every server at its peak.
When the check answers `no room` or `can't tell`, the finding's question
says so, with why (room_words). A finding whose flags say traffic grew (the
workload shape alert: the request rate above its normal, the median of the
7 days before) gets the lead "load xk". They are leads only: they are
offered in the finding's question, and the agent puts them on the leads
list if they fit. A flag never starts a run, and a twin run still needs its
plan and its go.

**Traffic leads** (#406, phase 5: #493). A traffic change is a cause, not a
problem. Alone, a shape flag opens no finding (group.triage records it as a
notice), apart from growth (`is_growth`). For a finding with a problem (a
flag linked to a goal, a main goal, or idle servers), `traffic_changes`
looks in the saved signals/<day>.json files for shape changes of the same
pool on the finding's days or the day after (a change fires on its second
day). They are looked up by date, never by attaching the flag, so one
change is a lead for every finding of its days, also when it was first
seen on a closed one. Each is a traffic lead (`traffic_words`): settings
tuned for the old traffic may no longer fit, and the agent names the
setting to sweep. A growth among them is a "load xk" lead too. A
watch-only flag is none of these.

A peer-group flag (one server against its peers, on a metric whose low side
reads as idle) is no "one server fewer" lead, whichever side of its peers
the server is on: it says load is uneven or that server has a problem, not
that the pool has a server to spare (when one server is quiet, the others
may carry its share). Its question points instead to the `router` check
(did work spread less evenly; left out for a pool with no router) and the
`compare` check (that server against its peers): peer_group_words. These
are suggestions only; nothing runs by itself.

Reads files only. Runs nothing.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender.sim import fields as FD, traffic as TR
from ascender.sim.growth import RATE_DIMENSIONS, is_growth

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
    "overloaded": "yes" (more than half the seeds OVERLOADED) | "some" (an
    OVERLOADED seed, not most) | "no" (every seed SETTLED) | "not known"
    (no seed OVERLOADED, and a seed INCOMPLETE or with no verdict),
    "reasons" (the OVERLOADED seeds'), "incomplete" (the INCOMPLETE seeds'
    reasons)}.

    INCOMPLETE is never "no": BLIS v0.26.0 (sim/saturation/settle.go) says
    INCOMPLETE for a latency tail too heavy to read before it tests whether
    the backlog grows, so a run whose backlog grows can come back
    INCOMPLETE."""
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
    elif n and states.get(SETTLED, 0) == n:
        word = "no"
    else:
        word = "not known"
    return {"states": states, "overloaded": word,
            "reasons": sorted({str(v["reason"]) for v in verdicts
                               if v and v.get("state") == OVERLOADED and v.get("reason")}),
            "incomplete": sorted({str(v["reason"]) for v in verdicts
                                  if v and v.get("state") == INCOMPLETE and v.get("reason")})}


def _settle_doubt(st: Mapping[str, Any]) -> Optional[str]:
    """Why a run's settle verdicts can't say whether the twin keeps up, or
    None (all SETTLED, or most OVERLOADED)."""
    word = st.get("overloaded")
    if word in ("no", "yes"):
        return None
    states = st.get("states") or {}
    n = sum(states.values()) if isinstance(states, Mapping) else 0
    seeds = ", ".join(f"{k} in {v}" for k, v in sorted(states.items())) if n else "none"
    out = f"BLIS's settle detector can't tell whether the twin keeps up (seeds: {seeds})"
    if word == "some":
        out = (f"BLIS's settle detector says OVERLOADED in {states.get(OVERLOADED, 0)} of {n} "
               f"seeds, not most (seeds: {seeds})")
    if st.get("incomplete"):
        out += "; INCOMPLETE: " + "; ".join(st["incomplete"])
    return out


def _pct(x: Any) -> str:
    return f"{x * 100:.3g}%" if isinstance(x, (int, float)) else "not known"


def limit(before: Mapping[str, Any], points: Sequence[Mapping[str, Any]],
          left_out: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """The first k where a goal the pool meets today is missed, or the twin
    overloads (more than half the seeds OVERLOADED).

    `before` is the before run's settle summary; each point is {"value": k,
    "goals": compare.build's goals, "requests": compare.build's requests,
    "settle": its settle summary}, in the order of k. A goal already missed
    at today's load is listed apart (`missed_today`): it can't mark a limit.
    Neither can overload when the twin is overloaded at today's load already.

    A k where the twin can't tell is not taken as fine: the settle detector
    not sure (INCOMPLETE, no verdict, or OVERLOADED in some seeds only), a
    goal met today that has no value at k (no request in the problem's
    windows finished), or more requests left unfinished than today (the
    time goals count only the requests that finished). Such a k is listed in
    `unsure`, and `sure` is False when one comes before the limit (or there
    is no limit): the limit is then "at k or lower", and "no limit" is
    never said.

    `left_out` lists the k that did not run ({"value": k, "why": ...}, as
    run.py's load["left_out"]). The twin can't tell at such a k either, so
    one below the limit (or with no limit) is listed in `unsure` too; "tried
    k" names only the k that ran. Never raises."""
    pts = sorted(points, key=lambda p: float(p["value"]))
    skipped = []
    for x in left_out or ():
        try:
            skipped.append((float(x["value"]), x.get("why")))
        except (KeyError, TypeError, ValueError):
            continue
    today = {}
    for p in pts:
        for g in p.get("goals") or []:
            if g.get("known") and g.get("result_before") and g.get("id") not in today:
                today[g["id"]] = g["result_before"]
    missed_today = sorted(gid for gid, r in today.items() if r == "missed")
    per_goal: dict[str, Any] = {gid: None for gid, r in today.items() if r == "met"}
    over_today = (before or {}).get("overloaded")
    # Overloaded at today's load already: overload can't mark a limit.
    over_counts = over_today != "yes"
    unsure: list[dict[str, Any]] = []
    today_doubt = _settle_doubt(before or {}) if over_counts else None
    if today_doubt:
        unsure.append({"k": 1, "why": [today_doubt]})
    first = None
    rows = []
    for p in pts:
        k = p["value"]
        goals = {g.get("id"): g for g in p.get("goals") or []}
        newly = [gid for gid in per_goal if (goals.get(gid) or {}).get("known")
                 and goals[gid].get("result_after") == "missed"]
        for gid in newly:
            if per_goal[gid] is None:
                per_goal[gid] = k
        st = p.get("settle") or {}
        over = st.get("overloaded")
        why = []
        d = _settle_doubt(st) if over_counts else None
        if d:
            why.append(d)
        for gid in per_goal:
            g = goals.get(gid)
            if not (g or {}).get("known"):
                why.append(f"goal {gid} has no value at this load ("
                           + str((g or {}).get("why") or "not compared") + ")")
        reqs = p.get("requests") or {}
        if reqs.get("worse"):
            a = _pct((reqs.get("after") or {}).get("value"))
            b = _pct((reqs.get("before") or {}).get("value"))
            why.append(f"more requests did not finish ({a} of the problem's windows' requests, "
                       f"{b} today); the time goals count only the requests that finished")
        rows.append({"k": k, "goals_missed": newly, "overloaded": over,
                     **({"unsure": why} if why else {})})
        if first is None and (newly or (over_counts and over == "yes")):
            first = {"k": k, "goals_missed": newly,
                     "overloaded": over_counts and over == "yes"}
        if first is None and why:
            unsure.append({"k": k, "why": why})
    for k, why in skipped:
        if first is None or k < float(first["k"]):
            unsure.append({"k": k, "why": [f"left out: {why or 'not run'}"]})
    unsure.sort(key=lambda u: float(u["k"]))
    sure = not unsure
    out: dict[str, Any] = {
        "k": first["k"] if first else None, "first": first, "by_k": rows,
        "goals": per_goal, "missed_today": missed_today,
        "overloaded_today": over_today, "sure": sure, "unsure": unsure,
        "how": ("the first k where a goal the pool meets at today's load is missed (its median "
                "over the seeds), or the twin overloads (more than half the seeds' settle "
                "verdicts OVERLOADED); goals missed at today's load already are listed apart, "
                "and overload marks no limit when the twin is overloaded at today's load "
                "already. A k where the twin can't tell (the settle detector not sure, a goal "
                "with no value, more requests left unfinished) is not taken as fine: the limit "
                "is then that k or lower")}
    ks = ", ".join(f"{p['value']:g}" for p in pts)
    doubt = "; ".join(("at today's load" if u["k"] == 1 else f"at x{u['k']:g}") + ": "
                      + "; ".join(u["why"]) for u in unsure)
    if first:
        why = []
        if first["goals_missed"]:
            why.append("goal " + ", ".join(map(str, first["goals_missed"])) + " is missed")
        if first["overloaded"]:
            why.append("the twin overloads (BLIS's settle detector)")
        out["words"] = (f"the limit is at load x{first['k']:g}"
                        + ("" if sure else " or lower") + ": " + " and ".join(why))
        if not sure:
            out["words"] += f"; below it the twin can't tell: {doubt}"
    elif not pts:
        out["words"] = "no load was tried"
    elif sure:
        out["words"] = (f"no limit up to load x{pts[-1]['value']:g} (tried k = {ks}): every goal "
                        "met today is still met"
                        + (", and the twin does not overload" if over_counts else ""))
    else:
        out["words"] = (f"no limit is shown up to load x{pts[-1]['value']:g} (tried k = {ks}), "
                        f"but the twin can't tell: {doubt}; so this run does not show that the "
                        "pool keeps up at these loads")
    if missed_today:
        out["words"] += ("; already missed at today's load: goal " + ", ".join(missed_today))
    if not over_counts:
        out["words"] += ("; the twin is overloaded at today's load already, so overload marks "
                         "no limit")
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


def has_problem(case: Mapping[str, Any]) -> bool:
    """Whether the finding is about a problem a traffic change can explain:
    a main goal, a flag linked to a goal, or servers that sit idle (waste)."""
    if (case.get("goal") or {}).get("goal_id"):
        return True
    for sig in case.get("signals") or []:
        key = sig.get("key") or {}
        src = sig.get("source") or key.get("source")
        if any(isinstance(x, Mapping) and x.get("goal_id") for x in sig.get("goals") or []):
            return True
        if _is_idle(sig):
            return True
    return False


def _day_after(day: str) -> Optional[str]:
    import datetime as dt
    try:
        return (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()
    except ValueError:
        return None


def traffic_changes(ws: Path, case: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The shape changes of the finding's pool on its days or the day after,
    from signals/<day>.json (module doc, "Traffic leads"): one per change,
    {fingerprint, title, days, growth}, by fingerprint. [] for a finding
    with no problem (has_problem), and for watch-only flags."""
    from ascender import signals as S
    if not has_problem(case):
        return []
    pool = str(case.get("pool_id") or "")
    days: set[str] = set()
    for sig in case.get("signals") or []:
        for d in sig.get("days") or []:
            days.add(str(d))
            after = _day_after(str(d))
            if after:
                days.add(after)
    out: dict[str, dict[str, Any]] = {}
    for day in sorted(days):
        try:
            doc = S.read(Path(ws), day)
        except (OSError, ValueError):
            continue
        for s in (doc or {}).get("signals") or []:
            if not isinstance(s, Mapping) or s.get("source") != "shape" or \
                    str(s.get("pool_id")) != pool or not S.opens_case(s):
                continue
            row = out.setdefault(str(s.get("fingerprint")), {
                "fingerprint": str(s.get("fingerprint")),
                "title": str(s.get("what") or s.get("title") or "a traffic number"),
                "days": [], "growth": False})
            row["days"].append(day)
            row["growth"] = row["growth"] or is_growth(s)
    return list(out.values())


def traffic_words(ws: Path, case: Mapping[str, Any]) -> str:
    """The traffic lead for the finding's question, or "" when no traffic
    change of its pool falls on its days (traffic_changes)."""
    changes = traffic_changes(ws, case)
    if not changes:
        return ""
    said = "; ".join(f"{c['title']} on {', '.join(c['days'])}" for c in changes)
    return (f"Traffic lead: the traffic changed on these days ({said}); settings tuned for "
            "the old traffic may no longer fit. A lead only, it starts nothing: if it fits, "
            "put it on the leads list (kind traffic) and name the setting to sweep.")


def _is_idle(sig: Mapping[str, Any]) -> bool:
    """An idle-server flag: a headroom entry for idle servers, or a role's
    room flag (ascender/signals.py room_signals)."""
    key = sig.get("key") or {}
    src = sig.get("source") or key.get("source")
    return (src == "headroom" and str(key.get("entry")) in IDLE_HEADROOM) or src == "room"


def _idle(case: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """(the titles of the finding's idle-server flags, the days they were
    seen, sorted)."""
    titles, days = [], set()
    for sig in case.get("signals") or []:
        key = sig.get("key") or {}
        src = sig.get("source") or key.get("source")
        if _is_idle(sig):
            titles.append(f"the {src} flag "
                          f"{sig.get('title') or sig.get('what') or key.get('entry')}")
            days.update(str(d) for d in sig.get("days") or [] if d)
            if sig.get("last_seen"):
                days.add(str(sig["last_seen"]))
    return titles, sorted(days)


def room_for(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The room check (ascender/room.py) for the finding's pool, on the
    newest stored day of its idle-server flags: {"day", "pool", "roles"} or
    {"day", "pool", "why"}; None when it has no idle-server flag."""
    from ascender import room
    titles, days = _idle(case)
    if not titles:
        return None
    pool_id = str(case.get("pool_id") or "")
    stored = [d for d in days if (Path(ws) / "snapshots" / d).is_dir()]
    if not stored:
        return {"day": days[-1] if days else None, "pool": pool_id, "titles": titles,
                "why": "no stored day of its idle-server flags to read"}
    day = stored[-1]
    try:
        doc = room.find_day(Path(ws), day, pools=[pool_id])
    except (OSError, ValueError, KeyError) as exc:     # RoomError, ScopeError are ValueErrors
        return {"day": day, "pool": pool_id, "titles": titles,
                "why": f"the room check could not run: {exc}"}
    p = (doc.get("pools") or {}).get(pool_id)
    if p is None:
        return {"day": day, "pool": pool_id, "titles": titles,
                "why": f"pool {pool_id!r} is not in cluster.yaml"}
    if not p.get("roles"):
        return {"day": day, "pool": pool_id, "titles": titles,
                "why": p.get("why") or "no servers read"}
    return {"day": day, "pool": pool_id, "titles": titles, "roles": p["roles"]}


def room_words(found: Optional[Mapping[str, Any]]) -> str:
    """For the finding's question: why its idle-server flags are no "one
    server fewer" lead (no role has room), or ""."""
    from ascender import room
    if not found:
        return ""
    roles = found.get("roles") or {}
    if any(a.get("answer") == room.ROOM for a in roles.values()):
        return ""
    day = found.get("day")
    why = ("; ".join(room.role_words(r, a) for r, a in sorted(roles.items()))
           if roles else f"{room.CANT_TELL}: {found.get('why')}")
    return (f"Its idle-server flag{'s' if len(found.get('titles') or []) > 1 else ''} "
            f"({'; '.join(found.get('titles') or [])}) "
            f"{'are' if len(found.get('titles') or []) > 1 else 'is'} no \"one server fewer\" "
            f"lead: no role has room at its busiest time on {day} ({why}). See `ascender room "
            f"--day {day}`. Only a role with room leads to \"one server fewer\".")


_UNSET: Any = object()


def _pool_waste(ws: Path, pool_id: str) -> Optional[dict[str, Any]]:
    """The pool's waste key as waste_key.waste reads it, or None when it
    has none, or objective.yaml can't be read (`objective check` names it)."""
    from ascender import objective, waste_key
    try:
        doc = objective.load(Path(ws))
    except (OSError, ValueError, yaml.YAMLError):
        return None
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    return waste_key.waste(pools.get(pool_id) if isinstance(pools, Mapping) else None)


def servers_fixed(ws: Path, pool_id: str) -> bool:
    """Whether the pool's waste goal says its number of servers may not
    change (objective.yaml `servers: fixed`, #491). False when the pool has
    no waste key, or one that can't be read."""
    from ascender import waste_key
    return (_pool_waste(ws, pool_id) or {}).get("servers") == waste_key.WASTE_SERVERS[1]


def fixed_words(ws: Path, found: Optional[Mapping[str, Any]]) -> str:
    """For the finding's question: why a role with room is no "one server
    fewer" lead when the pool's servers are fixed, or ""."""
    from ascender import room
    if not found or not any(a.get("answer") == room.ROOM
                            for a in (found.get("roles") or {}).values()):
        return ""
    pool_id = str(found.get("pool") or "")
    if not servers_fixed(ws, pool_id):
        return ""
    return (f"The room check on {found.get('day')} finds room, but pool {pool_id}'s waste goal "
            "says `servers: fixed` (objective.yaml): its number of servers may not change, so "
            "there is no \"one server fewer\" lead.")


def spare_kept(ws: Path, pool_id: str, role: str) -> int:
    """How many servers of `role` the pool's waste goal keeps spare
    (objective.yaml `keep_spare`): a number for every role, or one per role
    ({decode: 1}). 0 when the pool has no waste key, or one that can't be
    read (`objective check` names it). In a pool with no prefill/decode
    split (room.ALL), a count per role is added up: more is kept rather
    than less."""
    from ascender import room
    w = _pool_waste(ws, pool_id)
    spare = (w or {}).get("keep_spare", 0)
    if isinstance(spare, Mapping):
        return sum(spare.values()) if role == room.ALL else int(spare.get(role, 0))
    return int(spare)


def leads_for(ws: Path, case: Mapping[str, Any], *, found: Any = _UNSET
              ) -> list[dict[str, Any]]:
    """The capacity leads the finding's flags point to (module doc,
    "Leads"), each in the leads list's fields, open. [] when none. `found`:
    room_for's answer, when the caller has it already."""
    from ascender import room
    out: list[dict[str, Any]] = []
    grew: list[str] = []
    for sig in case.get("signals") or []:
        key = sig.get("key") or {}
        src = sig.get("source") or key.get("source")
        title = str(sig.get("title") or sig.get("what") or key.get("entry") or src)
        if src == "shape" and key.get("dimension") in RATE_DIMENSIONS and _grew(ws, sig):
            grew.append(f"the workload shape flag {title}")
    # A growth of the same days is a "load xk" lead on a problem finding too,
    # found by date (traffic_changes), not only when its flag is attached.
    have = {str(s.get("fingerprint")) for s in case.get("signals") or []}
    for c in traffic_changes(ws, case):
        if c["growth"] and c["fingerprint"] not in have:
            grew.append(f"the workload shape flag {c['title']} (on {', '.join(c['days'])})")
    if found is _UNSET:
        found = room_for(ws, case)
    fixed = bool(found) and servers_fixed(ws, str(found.get("pool") or ""))
    for role, a in sorted(((found or {}).get("roles") or {}).items()):
        if fixed or a.get("answer") != room.ROOM:
            continue
        spare = spare_kept(ws, str(found.get("pool") or ""), role)
        servers = a.get("servers")
        if spare and isinstance(servers, int) and spare + 1 >= servers:
            continue                    # every server it could take is kept spare
        setting = FD.step_words(-(spare + 1), None if role == room.ALL else role)
        shows = (f"whether the pool still meets its goals in its busiest window with "
                 f"{setting}: if it does, that server is not needed then")
        saw = (f"servers sit idle: {'; '.join(found['titles'])}; and the room check on "
               f"{found['day']} says {room.role_words(role, a)}")
        if spare:
            shows = (f"whether the pool still meets its goals in its busiest window with "
                     f"{setting}: if it does, one server is not needed then and {spare} "
                     f"still stay{'s' if spare == 1 else ''} spare")
            saw += (f"; the waste goal keeps {spare} "
                    f"{'' if role == room.ALL else role + ' '}server"
                    f"{'' if spare == 1 else 's'} spare (keep_spare)")
        out.append({
            "look": f"{setting}, on the pool twin",
            "shows": shows,
            "uses": "the pool twin and its traffic (a BLIS run)", "cost": "simulator",
            "likely": "medium", "saw": saw,
            "kind": "hardware", "state": "open", "setting": setting})
    if grew:
        out.append({
            "look": "the pool under more traffic (load xk), on the pool twin",
            "shows": ("the first load (k = 1.2, 1.5, 2) at which a goal the pool meets today is "
                      "missed, or the pool overloads"),
            "uses": "the pool twin and its traffic (a BLIS run)", "cost": "simulator",
            "likely": "medium", "saw": "traffic grew: " + "; ".join(grew), "kind": "traffic",
            "state": "open", "setting": "load"})
    return out


def _has_router(ws: Path, case: Mapping[str, Any]) -> bool:
    """Whether the finding's pool has a router: an EPP cluster.yaml
    declares for it, or one the verdict names in use on a flag day. False
    when neither can be read."""
    from ascender import goals
    from detectors.core import scope
    pool_id = case.get("pool_id")
    try:
        cluster = scope.load_cluster(Path(ws) / "cluster.yaml")
    except (OSError, scope.ScopeError):     # no cluster.yaml, or one that doesn't load
        return False
    if any(e.pool == pool_id for e in cluster.epps):
        return True
    days = {str(d) for sig in case.get("signals") or [] for d in sig.get("days") or []}
    for day in sorted(days):
        try:
            view = goals.pool_views(Path(ws), day, cluster).get(str(pool_id))
        except (OSError, ValueError):
            continue
        if view is not None and (view.epps or view.epp_match):
            return True
    return False


def peer_group_words(ws: Path, case: Mapping[str, Any]) -> str:
    """For the finding's question: the checks its peer-group flags on an
    idle-low metric point to (module doc, "Leads"), or "" when it has none."""
    titles = [str(sig.get("title") or sig.get("what") or "")
              for sig in case.get("signals") or []
              if (sig.get("source") or (sig.get("key") or {}).get("source")) == "peer_group"
              and (sig.get("key") or {}).get("direction") == IDLE_DIRECTION]
    if not titles:
        return ""
    cid = case.get("case_id") or "ID"
    checks = [("compare", "that server against its peers")]
    if _has_router(ws, case):
        checks.insert(0, ("router", "did work spread less evenly over the servers"))
    named = " and ".join(f"`{t}` ({why})" for t, why in checks)
    tools = " or ".join(f"`ascender case check {cid} --tool {t}`" for t, _ in checks)
    many = len(titles) > 1
    return (f"Its peer-group flag{'s' if many else ''} ({'; '.join(titles)}) "
            f"say{'' if many else 's'} one server differs from its peers: load is uneven, or that server has a "
            "problem. That is not a server to spare. Checks that may tell which: "
            f"{named}, with {tools}. These are suggestions only: nothing runs by itself.")


def leads_words(leads: Sequence[Mapping[str, Any]]) -> str:
    """The leads as one sentence for the finding's question, or ""."""
    if not leads:
        return ""
    parts = [f"\"{x['setting']}\" ({x['kind']}; {x['saw']})" for x in leads]
    return ("Its flags point to capacity leads for the simulator: " + "; ".join(parts)
            + ". They are leads only and start nothing: put one on the leads list (with that "
              "`setting` and `cost: simulator`) if it fits the question.")
