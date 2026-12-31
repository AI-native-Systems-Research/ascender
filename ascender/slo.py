"""The SLO check: each goal judged per window and against an error budget.

Part of the goal check (`ascender/goals.py`): every goal row in
`verdict/goals.json` carries an `slo` block beside the day's result. Offline,
from stored snapshots only, like the rest of the goal check.

Count requests, not quantiles. "p95 under 5 s" means "at most 5% of
requests over 5 s"; "errors under 0.2 %" means "at most 0.2% of requests
fail". Per window:

    share   the window's requests over the target (or failed), as a share
    burn    share / the allowed share
    result  missed when burn is over 1, met when it is not; "not known" when
            the window has fewer than `min_requests` requests or cannot be
            read (no points, a gap), with why. Missing is never met.

The share over a time target comes from the histogram's buckets: exact when
the target is a bucket edge, else read by a straight line inside the bucket
and marked so (`threshold_exact` false).

Per tier. A goal on EPP metrics (an EPP counter ratio, an EPP histogram) is
judged once per value of the EPP's `priority` label. A goal on vLLM metrics
is judged for the whole pool (tier `all`), as the server's view.

The error budget is the allowed share of the requests. Per tier:

    day      the budget used that day: failed / (allowed share x requests),
             over every window that could be read (`windows_not_read` says
             how many could not)
    period   the same over the rolling period: the day and the
             `budget_days` - 1 days before it ("not known" with fewer than
             `min_requests` requests in all, so a tiny tier never fires alone). Each earlier day comes from
             its own goals.json when that counted the same thing (`basis`),
             else from its stored snapshot. A day with neither is missing,
             and a period with a missing day is "not known" (its partial
             figure is given). Over 100%: "over".

Settings, per goal in objective.yaml, with pool-wide defaults under the
pool's `slo:` (see `settings`):

    window        1h     the length of each window (divides the day)
    window_overage 0.1   how far the day's missed windows must go over their
                         limits, together, before they open a finding: as a
                         share of the day's error budget (see below). 0:
                         every missed window opens one
    budget_days   7      the rolling period of the error budget, in days
    min_requests  to fit a window with fewer requests is "not known". Not
                         set: enough that 5 bad requests are needed to miss
                         (5 / the allowed share: 100 for a p95, 2500 for
                         0.2%). It follows the goal, never past traffic.
    tiers         none   EPP goals only: {priority value: target}; a tier not
                         named takes the goal's own target

Targets are the owner's. Nothing here derives one from past data.

Over the limits (`over_limits`, per tier). A missed window is always kept
as missed, but missed windows open a finding only when, together, they
went over their limits by at least `window_overage` of the day's error
budget:

    sum over the missed windows of (bad - allowed share x requests)
    / (allowed share x the requests of every window read that day)

With hourly windows and several goals per tier, a healthy pool misses one
window near its target on many days by chance; this keeps that out of the
findings (owner, issue #192). The rolling-period budget is not changed by
it.

On every missed window, the context from the same window: the pool's
request rate and tier mix, the average prompt and answer size (the tier's,
for an EPP goal), and the queue time p95 per server role. A part that
cannot be read says why; it never changes the result.

Fingerprints (`ascender/signals.py`, source `slo`): goal + tier + kind
(window or budget) + pool + cluster. No pod, no hour.

Same input, same output: no clock time, sorted output, rounded figures.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ascender import windows as wr

TIER_LABEL = "priority"
ALL = "all"
DEFAULT_WINDOW = "1h"
DEFAULT_BUDGET_DAYS = 7
DEFAULT_WINDOW_OVERAGE = 0.1
#: Not set by the owner: min_requests is what makes this many bad requests a miss.
BAD_FOR_A_MISS = 5
SETTINGS = ("window", "budget_days", "min_requests", "tiers", "window_overage")
TIERED = ("epp_ratio", "epp_histogram")
_ROUND = 6

#: The EPP request counter and per-request histograms used as context (newest
#: name first, then the older EPP name).
REQUESTS = ("llm_d_epp_request_total", "inference_objective_request_total")
PROMPT = ("llm_d_epp_request_input_tokens", "inference_objective_input_tokens")
ANSWER = ("llm_d_epp_request_output_tokens", "inference_objective_output_tokens")
QUEUE = "vllm_request_queue_time_seconds"


class SloError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #


def settings(goal: Mapping[str, Any], pool_doc: Mapping[str, Any]) -> dict[str, Any]:
    """The goal's settings: its own, else the pool's `slo:`, else the
    defaults. Raises SloError when one is not right."""
    pool = pool_doc.get("slo") or {}
    if not isinstance(pool, Mapping):
        raise SloError("the pool's slo: must be a mapping (window, budget_days, min_requests, "
                       "window_overage)")
    out: dict[str, Any] = {"window": DEFAULT_WINDOW, "budget_days": DEFAULT_BUDGET_DAYS,
                           "min_requests": None, "tiers": {},
                           "window_overage": DEFAULT_WINDOW_OVERAGE}
    for k in ("window", "budget_days", "min_requests", "window_overage"):
        if k in pool:
            out[k] = pool[k]
    for k in SETTINGS:
        if k in goal:
            out[k] = goal[k]
    try:
        wr.window_seconds(out["window"])
    except ValueError as exc:
        raise SloError(str(exc)) from None
    bd = out["budget_days"]
    if not isinstance(bd, int) or isinstance(bd, bool) or not 1 <= bd <= 366:
        raise SloError(f"budget_days {bd!r} must be a whole number of days, 1 to 366")
    mr = out["min_requests"]
    if mr is not None and (not isinstance(mr, int) or isinstance(mr, bool) or mr < 1):
        raise SloError(f"min_requests {mr!r} must be a whole number, 1 or more")
    wo = out["window_overage"]
    if not isinstance(wo, (int, float)) or isinstance(wo, bool) or not math.isfinite(wo) \
            or wo < 0:
        raise SloError(f"window_overage {wo!r} must be a number, 0 or more (0.1 is 10% of the "
                       "day's error budget)")
    tiers = out["tiers"] or {}
    if not isinstance(tiers, Mapping):
        raise SloError("tiers must map a priority value to a target, like {'40': '< 4 s'}")
    from ascender import goals
    for tier, target in tiers.items():
        try:
            goals.parse_target(target)
        except goals.GoalError as exc:
            raise SloError(f"tiers[{tier}]: {exc}") from None
    out["tiers"] = {str(k): str(v) for k, v in sorted(tiers.items(), key=lambda kv: str(kv[0]))}
    return out


def problems(goal: Mapping[str, Any], pool_doc: Mapping[str, Any]) -> list[str]:
    """For `ascender objective check`. Empty: fine."""
    try:
        s = settings(goal, pool_doc)
    except SloError as exc:
        return [str(exc)]
    from ascender import goals
    if goal.get("side") is not None:
        m, why = goals.parse_measure(goal)
        if m is None and why and why.startswith("side"):
            return [why]
    if s["tiers"]:
        m, _ = goals.parse_measure(goal)
        if m is not None and m.kind not in TIERED:
            return ["tiers: only a goal on EPP metrics is judged per tier"]
    return []


# --------------------------------------------------------------------------- #
# Counting one day
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Count:
    """One window: its requests and the bad ones among them, or why not known."""
    requests: Optional[float]
    bad: Optional[float]
    exact: bool = True
    why: Optional[str] = None
    #: bucket edges left out because not every series had them (windows.py)
    edges_dropped: tuple[float, ...] = ()


class Cache:
    """Per check: each day's pool views and series, and each day's counts."""

    def __init__(self, ws: Path, cluster: Any, days: Optional[dict[str, Any]] = None) -> None:
        self.ws = Path(ws)
        self.cluster = cluster
        self._days = dict(days or {})
        self._counts: dict[Any, Any] = {}
        self._tables: dict[Any, wr.Table] = {}
        self._context: dict[Any, Any] = {}

    def seed(self, day: str, views: Any, series: wr.Series) -> None:
        self._days[day] = (views, series)

    def release(self, day: str) -> None:
        """Let go of what a day's series read whole (a replay keeps going)."""
        got = self._days.get(day)
        if got is not None:
            got[1]._cache.clear()

    def day(self, day: str) -> Optional[tuple[Any, wr.Series]]:
        if day not in self._days:
            from ascender import goals
            snap = self.ws / "snapshots" / day
            if not (snap / "series").is_dir() or not (snap / "verdict" / "summary.json").is_file():
                self._days[day] = None
            else:
                self._days[day] = (goals.pool_views(self.ws, day, self.cluster), wr.Series(snap))
        return self._days[day]


def _basis(m: Any, threshold: Optional[float]) -> dict[str, Any]:
    """What a tier's counts count: an earlier day's counts are used only
    when they counted the same thing."""
    out = {"measure": m.kind, "metric": m.a, "of": m.b, "role": m.role,
           "match": dict(m.match), "threshold": threshold}
    if getattr(m, "side", None):
        out["side"] = m.side            # a changed side is a changed basis
    return out


def counts(m: Any, view: Any, series: wr.Series, day: str, length: Any,
           threshold: Callable[[str], Optional[float]], *, cache: Optional[Cache] = None
           ) -> tuple[Optional[dict[str, list[Count]]], Optional[str]]:
    """({tier: [Count per window]}, None), or (None, why not known)."""
    from ascender import goals

    def table(kind: str, metric: str, by: tuple[str, ...], keep: Any, what: Any) -> wr.Table:
        fn = wr.counter_table if kind == "counter" else wr.bucket_table
        if cache is None:
            return fn(series, metric, day, length, by=by, keep=keep)
        key = (day, view.pool.id, kind, metric, by, str(wr.window_seconds(length)), what)
        if key not in cache._tables:
            cache._tables[key] = fn(series, metric, day, length, by=by, keep=keep)
        return cache._tables[key]
    if m.kind == "epp_ratio":
        if view.epps is None:
            return None, view.epp_why or "the EPPs that carried the pool's traffic are not known"
        keep = goals.epp_keep(view)
        den = table("counter", m.b, (TIER_LABEL,), keep, "epp")
        if not den.known:
            return None, den.why
        num = table("counter", m.a, (TIER_LABEL,), keep, "epp")
        if num.missing == wr.NO_SERIES and not series.files(m.a):
            return None, num.why
        out = {}
        for (tier,), row in den.groups.items():
            errs = num.groups.get((tier,))
            cs = []
            for i, d in enumerate(row):
                if not d.known:
                    cs.append(Count(None, None, why=d.why))
                    continue
                # An error counter appears at its first error: no series, or no
                # step in the window, is no error. A gap in one is not known.
                e = errs[i] if errs else None
                if e is not None and e.missing == wr.GAP:
                    cs.append(Count(None, None, why=e.why))
                else:
                    cs.append(Count(d.value, e.value if e is not None and e.known else 0.0))
            out[tier] = cs
        return out, None
    if m.kind == "epp_histogram":
        if view.epps is None:
            return None, view.epp_why or "the EPPs that carried the pool's traffic are not known"
        view, why = goals.side_view(view, m)
        if view is None:
            return None, why
        t = table("bucket", m.a + "_bucket", (TIER_LABEL,), goals.epp_keep(view, m),
                  ("epp", m.match, m.side))
    elif m.kind == "histogram":
        if view.shared_namespace and not view.server_label:
            return None, ("the pool shares its namespace and the day's snapshot names no server "
                          "label for it, so its servers cannot be told apart")
        t = table("bucket", m.a + "_bucket", (), goals.server_keep(view, m.role),
                  ("role", m.role))
    else:
        return None, f"a {m.kind} goal has no windows"
    if not t.known:
        if m.kind == "epp_histogram" and series.files(m.a + "_bucket"):
            return None, (f"no {m.a}_bucket series on the pool's EPPs ({', '.join(view.epps)})"
                          + (f" with {goals._match_text(m)}" if m.match else ""))
        return None, t.why
    out = {}
    for g, row in t.groups.items():
        tier = g[0] if g else ALL
        th = threshold(tier)
        cs = []
        for r in row:
            if not r.known:
                cs.append(Count(None, None, why=r.why))
                continue
            sh = wr.share_over(r.value, th)
            if sh.value is not None:
                cs.append(Count(sh.requests, sh.value * sh.requests, exact=sh.exact,
                                edges_dropped=r.edges_dropped))
            elif sh.requests == 0:
                cs.append(Count(0.0, 0.0))
            else:
                cs.append(Count(None, None, why=sh.why))
        out[tier] = cs
    return out, None


# --------------------------------------------------------------------------- #
# Judging
# --------------------------------------------------------------------------- #


def _not_known(why: str, **extra: Any) -> dict[str, Any]:
    return dict({"result": "not known", "why": why}, **extra)


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), _ROUND)


def _hhmm(t: float) -> str:
    return wr._hhmm(t)


def _limit(m: Any, target_text: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """{"allowed": share, "threshold": value or None}, or (None, why)."""
    from ascender import goals
    try:
        op, value, unit = goals.parse_target(target_text)
    except goals.GoalError as exc:
        return None, str(exc)
    if op not in ("<", "<="):
        return None, (f"target {target_text!r}: the SLO check reads upper limits only "
                      "(< or <=)")
    if m.kind == "epp_ratio":
        allowed = value / 100.0 if unit == "%" else value
        threshold = None
    else:
        allowed = 1.0 - float(m.quantile)
        threshold = value / 1000.0 if unit == "ms" else value
    if not 0.0 < allowed < 1.0:
        return None, f"target {target_text!r} allows a share of {allowed:g}; it must be above 0 and below 1"
    return {"allowed": allowed, "threshold": threshold}, None


def judge(ws: Path, day: str, goal: Mapping[str, Any], pool_doc: Mapping[str, Any],
          view: Any, series: wr.Series, *, cluster: Any, cache: Optional[Cache] = None
          ) -> dict[str, Any]:
    """The goal's `slo` block for one day."""
    from ascender import goals
    cache = cache or Cache(ws, cluster, {day: (None, series)})
    try:
        s = settings(goal, pool_doc)
    except SloError as exc:
        return _not_known(f"the SLO settings are not right: {exc}")
    head = {"window": str(s["window"]), "budget_days": s["budget_days"]}
    try:
        goals.parse_target(goal.get("target"))
    except goals.GoalError as exc:
        return _not_known(str(exc), **head)
    m, why = goals.parse_measure(goal)
    if m is None:
        return _not_known(why, **head)
    if m.kind not in TIERED + ("histogram",):
        return _not_known(f"a {m.kind} figure is made once a day; it has no windows", **head)
    if s["tiers"] and m.kind not in TIERED:
        return _not_known("tiers: only a goal on EPP metrics is judged per tier", **head)
    head["per"] = "tier" if m.kind in TIERED else "pool"

    limits: dict[str, Any] = {}

    def limit(tier: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
        if tier not in limits:
            limits[tier] = _limit(m, s["tiers"].get(tier, str(goal.get("target"))))
        return limits[tier]

    def threshold(tier: str) -> Optional[float]:
        lim, _ = limit(tier)
        return lim["threshold"] if lim else math.inf

    got, why = counts(m, view, series, day, s["window"], threshold, cache=cache)
    if got is None:
        return _not_known(why, **head)
    spans = wr.windows(day, s["window"])
    tiers_out: dict[str, Any] = {}
    names = sorted(set(got) | set(s["tiers"]))
    for tier in names:
        target = s["tiers"].get(tier, str(goal.get("target")))
        lim, lwhy = limit(tier)
        if lim is None:
            tiers_out[tier] = _not_known(lwhy, target=target)
            continue
        if tier not in got:
            tiers_out[tier] = _not_known(f"no series for tier {tier} on this pool that day",
                                         target=target)
            continue
        tiers_out[tier] = _judge_tier(
            got[tier], spans, target=target, allowed=lim["allowed"],
            min_requests=s["min_requests"] or math.ceil(BAD_FOR_A_MISS / lim["allowed"] - 1e-9),
            basis=_basis(m, lim["threshold"]), window_overage=float(s["window_overage"]))
        t = tiers_out[tier]
        t["period"] = _period(cache, day, s["budget_days"], goal, view.pool.id, tier, m,
                              lim, t["day"], s["window"], t["min_requests"])
        missed = [i for i, w in enumerate(t["windows"]) if w["result"] == "missed"]
        if missed:
            t["context"] = {t["windows"][i]["start"]: context(
                cache, day, view, series, s["window"], i, tier if tier != ALL else None)
                for i in missed}
    results = [t["result"] for t in tiers_out.values()]
    out = dict(head, tiers=tiers_out)
    if "missed" in results:
        out["result"] = "missed"
    elif "met" in results:
        out["result"] = "met"
    else:
        out.update(_not_known("no tier had a window that could be judged"))
    return out


def _judge_tier(cs: list[Count], spans: list[tuple[float, float]], *, target: str,
                allowed: float, min_requests: int, basis: Mapping[str, Any],
                window_overage: float = DEFAULT_WINDOW_OVERAGE) -> dict[str, Any]:
    rows = []
    few = unread = 0
    for (start, _end), c in zip(spans, cs):
        row: dict[str, Any] = {"start": _hhmm(start)}
        if c.requests is None:
            unread += 1
            rows.append(dict(row, result="not known", why=c.why))
            continue
        row["requests"] = _r(c.requests)
        row["bad"] = _r(c.bad)
        if c.requests < min_requests:
            few += 1
            rows.append(dict(row, result="not known",
                             why=f"{c.requests:g} requests, fewer than min_requests "
                                 f"({min_requests})"))
            continue
        share = c.bad / c.requests
        burn = share / allowed
        rows.append(dict(row, share=_r(share), burn=_r(burn),
                         result="missed" if burn > 1.0 + 1e-12 else "met"))
    known = [c for c in cs if c.requests is not None]
    # With no window read, the day's counts are not known (never 0).
    req = sum(c.requests for c in known) if known else None
    bad = sum(c.bad for c in known) if known else None
    day_doc = {"requests": _r(req), "bad": _r(bad), "windows_not_read": unread,
               "budget_used": _r(bad / (allowed * req)) if req else None}
    missed = [w for w in rows if w["result"] == "missed"]
    out: dict[str, Any] = {
        "target": target, "allowed_share": _r(allowed), "min_requests": min_requests,
        "basis": dict(basis), "threshold_exact": all(c.exact for c in known),
        "windows_missed": len(missed), "windows_met": sum(w["result"] == "met" for w in rows),
        "windows_too_few": few, "windows_not_read": unread, "day": day_doc, "windows": rows}
    if missed:
        worst = max(missed, key=lambda w: (w["burn"], w["start"]))
        out["worst"] = {k: worst[k] for k in ("start", "burn", "share", "requests")}
        out["result"] = "missed"
        over = sum(w["bad"] - allowed * w["requests"] for w in missed)
        budget = allowed * req
        share = over / budget if budget else None
        out["over_limits"] = {
            "bad_over": _r(over), "day_budget": _r(budget), "share": _r(share),
            "needs": _r(window_overage),
            "opens_finding": share is not None and share >= window_overage - 1e-12}
    elif out["windows_met"]:
        out["result"] = "met"
    else:
        out["result"] = "not known"
        out["why"] = (f"no window could be judged: {few} had fewer than {min_requests} "
                      f"requests, {unread} could not be read")
    dropped = sorted({e for c in known for e in c.edges_dropped})
    if dropped:
        out["edges_dropped"] = dropped
    if not out["threshold_exact"] and basis.get("threshold") is not None:
        out["note"] = (f"the target ({basis['threshold']:g}) is not a bucket edge; the share "
                       "over it is read by a straight line inside the bucket")
    return out


# --------------------------------------------------------------------------- #
# The rolling period
# --------------------------------------------------------------------------- #


def _days_before(day: str, n: int) -> list[str]:
    d = date.fromisoformat(day)
    return [(d - timedelta(days=i)).isoformat() for i in range(n - 1, 0, -1)]


def _stored_day(ws: Path, d: str, goal_id: str, pool_id: str, tier: str,
                basis: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The tier's day counts from that day's own goals.json, if it counted the
    same thing."""
    from ascender import goals
    doc = goals.read(ws, d)
    if not doc:
        return None
    for row in ((doc.get("pools") or {}).get(pool_id) or {}).get("goals") or []:
        if row.get("id") != goal_id:
            continue
        t = ((row.get("slo") or {}).get("tiers") or {}).get(tier) or {}
        day_doc = t.get("day") or {}
        # A day none of whose windows was read has no counts (an older
        # goals.json wrote 0 for it): it is read again, never taken as 0.
        dark = bool(t.get("windows")) and \
            int(day_doc.get("windows_not_read") or 0) >= len(t["windows"])
        if t.get("basis") == dict(basis) and day_doc.get("requests") is not None and not dark:
            return {"requests": day_doc["requests"], "bad": day_doc["bad"],
                    "windows_not_read": day_doc.get("windows_not_read", 0), "from": "goals.json"}
    return None


def _counted_day(cache: Cache, d: str, pool_id: str, tier: str, m: Any,
                 lim: Mapping[str, Any], length: Any) -> tuple[Optional[dict[str, Any]], str]:
    """The tier's day counts read again from that day's snapshot."""
    # A gap makes a whole window not read, so 1h and 30m windows of one day
    # count different requests: the window length is part of the key.
    key = (d, pool_id, json.dumps(_basis(m, lim["threshold"]), sort_keys=True),
           wr.window_seconds(length))
    if key not in cache._counts:
        got = cache.day(d)
        if got is None:
            cache._counts[key] = (None, "no stored snapshot with raw data and a verdict")
        else:
            views, series = got
            cache._counts[key] = counts(m, views[pool_id], series, d, length,
                                        lambda _t: lim["threshold"], cache=cache)
    by_tier, why = cache._counts[key]
    if by_tier is None:
        return None, why
    cs = by_tier.get(tier)
    if cs is None:
        # the metric was read, and the tier has no series: no requests that day
        return {"requests": 0.0, "bad": 0.0, "windows_not_read": 0, "from": "snapshot"}, ""
    known = [c for c in cs if c.requests is not None]
    if not known:
        return None, "no window of that day could be read"
    return {"requests": _r(sum(c.requests for c in known)),
            "bad": _r(sum(c.bad for c in known)),
            "windows_not_read": len(cs) - len(known), "from": "snapshot"}, ""


def _period(cache: Cache, day: str, budget_days: int, goal: Mapping[str, Any], pool_id: str,
            tier: str, m: Any, lim: Mapping[str, Any], today: Mapping[str, Any],
            length: Any, min_requests: int) -> dict[str, Any]:
    days = []
    missing = []
    for d in _days_before(day, budget_days):
        got = _stored_day(cache.ws, d, str(goal.get("id")), pool_id, tier,
                          _basis(m, lim["threshold"]))
        if got is None:
            got, why = _counted_day(cache, d, pool_id, tier, m, lim, length)
            if got is None:
                missing.append({"day": d, "why": why})
                continue
        days.append(dict(got, day=d))
    if today["requests"] is None:
        missing.append({"day": day, "why": "no window of this day could be read"})
    else:
        days.append({"day": day, "requests": today["requests"], "bad": today["bad"],
                     "windows_not_read": today["windows_not_read"], "from": "this day"})
    req = sum(x["requests"] or 0.0 for x in days)
    bad = sum(x["bad"] or 0.0 for x in days)
    used = _r(bad / (lim["allowed"] * req)) if req > 0 else None
    before = _days_before(day, budget_days)
    unread = sum(int(x.get("windows_not_read") or 0) for x in days)
    out: dict[str, Any] = {"from": before[0] if before else day, "to": day,
                           "days": days, "missing": missing,
                           "requests": _r(req), "bad": _r(bad), "budget_used": used,
                           "windows_not_read": unread}
    if missing:
        out["result"] = "not known"
        out["why"] = (f"{len(missing)} of {budget_days} days missing: "
                      + ", ".join(x["day"] for x in missing)
                      + (f"; the {len(days)} days there used {used:.0%} of their budget"
                         if used is not None else ""))
    elif used is None:
        out["result"] = "not known"
        out["why"] = "no requests in the period"
    elif req < min_requests:
        out["result"] = "not known"
        out["why"] = (f"{req:g} requests in the period, fewer than min_requests "
                      f"({min_requests})")
    else:
        out["result"] = "over" if used > 1.0 + 1e-12 else "within"
        if unread:
            out["note"] = (f"{unread} windows of the period could not be read; the budget "
                           "counts only the windows read")
    return out


# --------------------------------------------------------------------------- #
# Context on a missed window
# --------------------------------------------------------------------------- #


def _first(series: wr.Series, names: tuple[str, ...], suffix: str = "") -> Optional[str]:
    for n in names:
        if series.files(n + suffix):
            return n
    return None


def context(cache: Cache, day: str, view: Any, series: wr.Series, length: Any, i: int,
            tier: Optional[str], *, spans: Optional[list[tuple[float, float]]] = None
            ) -> dict[str, Any]:
    """What else the window shows. Each part is a value, or {"not known": why}.
    The window is the i-th of `length`, or the i-th of `spans` (a busy
    period, ascender/busy.py)."""
    from ascender import goals
    if spans is not None:
        w = spans[i][1] - spans[i][0]
        shape: Any = ("spans", tuple(spans))
    else:
        w = wr.window_seconds(length)
        # Goals of one pool may set different windows: a table of 1h windows
        # is not one of 30m windows.
        shape = ("length", w)

    def table(kind: str, metric: str, by: tuple[str, ...], keep: Any) -> wr.Table:
        key = (day, view.pool.id, kind, metric, by, shape)
        if key not in cache._context:
            fn = wr.counter_table if kind == "counter" else wr.bucket_table
            if spans is not None:
                cache._context[key] = fn(series, metric, day, by=by, keep=keep, spans=spans)
            else:
                cache._context[key] = fn(series, metric, day, length, by=by, keep=keep)
        return cache._context[key]

    out: dict[str, Any] = {}
    if view.epps is None:
        why = view.epp_why or "the pool's EPPs are not known"
        for k in ("requests_per_s", "tier_mix", "prompt_tokens_mean", "answer_tokens_mean"):
            out[k] = {"not known": why}
    else:
        keep = goals.epp_keep(view)
        name = _first(series, REQUESTS)
        if name is None:
            out["requests_per_s"] = out["tier_mix"] = {"not known": "no EPP request counter stored"}
        else:
            t = table("counter", name, (TIER_LABEL,), keep)
            vals = {g[0]: row[i] for g, row in t.groups.items()} if t.known else {}
            if not t.known or not vals or not all(r.known for r in vals.values()):
                bad = next((r.why for r in vals.values() if not r.known), t.why)
                out["requests_per_s"] = out["tier_mix"] = {"not known": bad or "not read"}
            else:
                total = sum(r.value for r in vals.values())
                out["requests_per_s"] = _r(total / w)
                out["tier_mix"] = ({k: _r(r.value / total) for k, r in sorted(vals.items())}
                                   if total > 0 else {"not known": "no requests in the window"})
        for key, names in (("prompt_tokens_mean", PROMPT), ("answer_tokens_mean", ANSWER)):
            fam = _first(series, names, "_sum")
            if fam is None:
                out[key] = {"not known": f"no {names[0]}_sum stored"}
                continue
            by = (TIER_LABEL,) if tier is not None else ()
            sm = table("counter", fam + "_sum", by, keep)
            ct = table("counter", fam + "_count", by, keep)
            g = (tier,) if tier is not None else ()
            a = sm.groups.get(g, (None,) * (i + 1))[i] if sm.known else None
            b = ct.groups.get(g, (None,) * (i + 1))[i] if ct.known else None
            if a is None or b is None or not a.known or not b.known:
                out[key] = {"not known": (a.why if a is not None and not a.known else
                                          b.why if b is not None and not b.known else
                                          f"no {fam} series for this window")}
            elif b.value <= 0:
                out[key] = {"not known": "no requests reported token counts in the window"}
            else:
                out[key] = _r(a.value / b.value)
    # queue time p95 per role, on the pool's servers
    if view.shared_namespace and not view.server_label:
        out["queue_time_p95_s"] = {"not known": "the pool's servers cannot be told apart"}
    elif not series.files(QUEUE + "_bucket"):
        out["queue_time_p95_s"] = {"not known": f"no {QUEUE}_bucket stored"}
    else:
        role_label = view.pool.role_label
        # by pod too, so a series without the role label gets its role from
        # the pod name, as the goal check reads it (goals.server_role)
        t = table("bucket", QUEUE + "_bucket", (role_label, "pod"),
                  goals.server_keep(view, None))
        if not t.known:
            out["queue_time_p95_s"] = {"not known": t.why}
        else:
            rows: dict[str, list[wr.Reading]] = {}
            for (label, pod), row in sorted(t.groups.items()):
                role = goals.server_role({role_label: label, "pod": pod}, role_label)[0]
                rows.setdefault(role, []).append(row[i])
            per = {}
            for role, rs in sorted(rows.items()):
                gap = next((r for r in rs if r.missing == wr.GAP), None)
                known = [r.value for r in rs if r.known]
                buckets = wr.add_buckets(known)[0] if gap is None and known else None
                q = wr.quantile(buckets, 0.95) if buckets else None
                why = (gap.why if gap is not None else
                       next((r.why for r in rs if not r.known), None) if not known else None)
                per[role] = (_r(q) if q is not None else
                             {"not known": why or "no requests in the window"})
            out["queue_time_p95_s"] = per
    return out


# --------------------------------------------------------------------------- #
# Words
# --------------------------------------------------------------------------- #


def lines(block: Optional[Mapping[str, Any]]) -> list[str]:
    """Short lines for `ascender goals` and the tick."""
    if not block:
        return []
    if block.get("result") == "not known" and not block.get("tiers"):
        return [f"slo: not known ({block.get('why')})"]
    out = []
    for tier, t in (block.get("tiers") or {}).items():
        name = "pool" if tier == ALL else f"tier {tier}"
        if t.get("result") == "not known" and "windows" not in t:
            out.append(f"slo {name}: not known ({t.get('why')})")
            continue
        part = (f"slo {name}: {t['windows_missed']} of {len(t['windows'])} "
                f"{block.get('window')} windows missed")
        if t.get("worst"):
            part += f" (worst {t['worst']['start']} UTC, burn {t['worst']['burn']:.2f})"
        if t["windows_too_few"] or t["windows_not_read"]:
            part += (f", {t['windows_too_few']} too few requests, "
                     f"{t['windows_not_read']} not read")
        p = t.get("period") or {}
        if p.get("result") in ("over", "within"):
            part += f"; {block.get('budget_days')}-day budget {p['budget_used']:.0%} used"
        else:
            part += f"; {block.get('budget_days')}-day budget not known"
        out.append(part)
    return out
