"""Before and after, on every goal of the pool (#209, phase 5).

The before/after run (`python -m ascender.sim.run PREP`, ascender/sim/run.py)
runs the pool twin as it is and with one change, on the same traffic with
the same seeds. This module reads both sets of Result rows and writes
`compare.json`: for every goal of the pool (objective.yaml, ascender/goals.py)
the value before, the value after, and the difference, each with its range
over the seeds.

**Which goals the simulator can answer.** A goal on a latency histogram:
TTFT (`time_to_first_token`, `ttft`), time per output token
(`time_per_output_token`, `inter_token_latency`, `tpot`), the EPP's
normalized time per output token (`normalized_time_per_output_token`: the
request's whole time divided by its output tokens, so TTFT is in it; read
as a row's `e2e_us / output_tokens`, never as `tpot_us`), end-to-end time
(`e2e_request_latency`, the EPP's request `duration`) or vLLM's queue time
(`request_queue_time`: the wait in the server's own queue; read as a row's
`scheduling_delay_us - gateway_queue_delay_us`, because BLIS counts the
scheduling delay from the client's arrival, so it holds the router's
flow-control queue too). Its quantile is read from the simulated requests
that arrived in the problem's windows (the traffic's windows that are not
warm-up), over every server: a Result row says no role. Any other goal (a
counter ratio, a headroom figure, an EPP histogram of one tier or of the
prefill side) is "not known" here, with why: never guessed. So is a goal
on a vLLM server histogram in a prefill/decode pool: it measures one
role's servers, and a Result row gives the request's times end to end
(the KV transfer and the other role's part are in them).

**Requests that did not finish.** The time goals count only the requests
that have the time: a request BLIS dropped, timed out, or left queued or
running at the end of the run has none. So a change that sheds load can
look like a gain. Each seed's fates (how each request in the problem's
windows ended) are counted before and after, and when the share of
requests that did not complete goes up, that is a side effect too, and
each time goal says its value leaves those requests out.

**Ranges.** Each seed gives one value before and one after. "before" and
"after" are the medians over the seeds, with the lowest and highest. The
difference is worked out per seed (after minus before, the same seed and
so the same requests), then its median, lowest and highest. That keeps the
noise both runs share out of the difference.

**Worse.** The goal's target says which way is better (`< 2 s`: lower).
A goal whose median difference goes the wrong way is a side effect: the
answer names it. When the whole range goes that way it is `worse: "yes"`;
when the range also holds no change or a gain, `worse: "maybe"`.

The same is done for the check's own measures (TTFT and time per output
token, p50 and p90, end-to-end p50 and p90), so a pool with no goals still
gets a before and after.

**Every seed.** Each goal also says whether it is met on every seed, before
(`before_every_seed`) and after (`after_every_seed`): "met", "missed" (on at
least one seed) or None (a seed has no value). The waste sweep rule below
reads these.

**Preemptions.** Work vLLM redoes after it preempts a request is waste. Each
seed's preemptions are the sum of the `preemptions` field of the request rows
in the problem's windows, before and after (`preemptions`). BLIS v0.26.0
(cmd/result_rows.go) counts them for every request but leaves the field out
of a row when the count is 0 (`omitempty`), so a row without it counts as 0.
Only a seed with no rows in the windows has no count; with no seed counted
both before and after, `known` is False.

**The waste sweep rule** (#406, phase 4: #492). When the finding's goal is
the pool's waste (`waste`), `best` picks the value that saves most among
the values that keep every judged goal met on every seed. A judged goal is
a service goal the simulator reads and the twin meets on every seed of the
before run. The others are listed as not tested, with why: a goal the twin
misses before can't tell a change apart (the twin's TTFT runs high, as the
replay has no shared prefix), so it refuses no value. A goal that gets worse
but stays met is a side effect, not a refusal. The saving counted is the
preemptions (idle servers are counted by a "one server fewer" run, not by a
sweep, and prefix-cache waste can't be tested yet). When the saving can't
be counted, nothing is picked, and why: the fastest value is never a stand-in.
With no judged goal, nothing is said about safety. "Safe" is said only as
"safe for the goals tested".
"""
from __future__ import annotations

import math
import statistics
from typing import Any, Mapping, Optional, Sequence

SCHEMA = "blis-compare/1"
FILE = "compare.json"

#: Row fields of a Result (blisrun.read_result), in microseconds. "ntpot"
#: and "queue" are worked out from two fields each (row_value).
FIELDS = {"ttft": "ttft_us", "tpot": "tpot_us", "e2e": "e2e_us",
          "ntpot": "e2e_us", "queue": "scheduling_delay_us"}
WORDS = {"ttft": "TTFT", "tpot": "time per output token", "e2e": "end-to-end time",
         "ntpot": "normalized time per output token (end-to-end time / output tokens)",
         "queue": "queue time in the server's own queue (scheduling delay minus the wait in "
                  "the router's queue)"}
#: Words in a histogram's name -> the row field it is. The first that
#: matches wins, so the normalized one comes before time_per_output_token.
_NAMES = (("time_to_first_token", "ttft"), ("ttft", "ttft"),
          ("normalized_time_per_output_token", "ntpot"),
          ("time_per_output_token", "tpot"), ("inter_token_latency", "tpot"),
          ("tpot", "tpot"), ("e2e_request_latency", "e2e"), ("request_duration", "e2e"),
          ("request_queue_time", "queue"))
#: The fate of a request that finished (BLIS Result, result.go FateCompleted).
COMPLETED = "completed"
#: A request row's preemption count (the waste sweep rule's saving).
PREEMPTIONS = "preemptions"
#: The goal ID of a pool's waste (ascender/waste_key.py WASTE).
WASTE = "waste"
#: The check's measures, compared too (ms).
MEASURES = (("ttft_p50", "ttft", 0.5), ("ttft_p90", "ttft", 0.9),
            ("tpot_p50", "tpot", 0.5), ("tpot_p90", "tpot", 0.9),
            ("e2e_p50", "e2e", 0.5), ("e2e_p90", "e2e", 0.9))


def percentile(xs: Sequence[float], q: float) -> Optional[float]:
    if not xs:
        return None
    s = sorted(xs)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _field_of(name: str) -> Optional[str]:
    low = name.lower().replace(":", "_")
    for word, field in _NAMES:
        if word in low:
            return field
    return None


def goal_specs(objective: Optional[Mapping[str, Any]], pool_id: str, *,
               pd: bool = False) -> list[dict[str, Any]]:
    """Every goal of the pool, with how the simulator reads it (or why not).
    `pd`: the pool twin has prefill and decode servers."""
    from ascender import goals as G
    gl = ((((objective or {}).get("pools") or {}).get(pool_id) or {}).get("goals")) or []
    out = []
    for g in gl:
        if not isinstance(g, Mapping):
            continue
        spec: dict[str, Any] = {"id": g.get("id"), "what": g.get("what"),
                                "metric": g.get("metric"), "target": g.get("target")}
        try:
            op, target, unit = G.parse_target(g.get("target"))
        except G.GoalError as e:
            out.append(dict(spec, why=str(e)))
            continue
        spec.update(op=op, target_value=target, better="lower" if op in ("<", "<=")
                    else "higher" if op in (">", ">=") else None)
        m, why = G.parse_measure(g)
        if m is None:
            out.append(dict(spec, why=why))
            continue
        if m.kind not in ("histogram", "epp_histogram") or not m.seconds:
            out.append(dict(spec, why="the simulator gives request times only; this goal is "
                                      "a " + {"epp_ratio": "counter ratio",
                                              "headroom": "headroom figure"}.get(
                                          m.kind, "histogram of sizes, not times")))
            continue
        if m.match or m.side:
            out.append(dict(spec, why="the simulated requests carry no tier or prefill-side "
                                      "label, so a goal on one tier or side can't be read"))
            continue
        if pd and m.kind == "histogram":
            out.append(dict(spec, why="in a prefill/decode pool a vLLM server histogram "
                                      "measures one role's servers, and a simulated request's "
                                      "times are end to end (with the KV transfer and the "
                                      "other role's part), so this goal can't be read"))
            continue
        field = _field_of(m.a)
        if field is None:
            out.append(dict(spec, why=f"{m.a} is not a request time the simulator gives "
                                      "(TTFT, time per output token, end-to-end or queue "
                                      "time)"))
            continue
        out.append(dict(spec, field=field, q=m.quantile,
                        unit="ms" if unit == "ms" else "s",
                        read_as=f"the {WORDS[field]} p{m.quantile * 100:g} of the simulated "
                                "requests in the problem's windows, every server"
                                + (f" (the goal names role {m.role}; a Result row names "
                                   "no role)" if m.role else "")))
    return out


def in_windows(rows: Sequence[Mapping[str, Any]], *, t0: float,
               wins: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The rows that arrived in the windows (epoch seconds; BLIS time 0 at t0)."""
    spans = [(float(w["start"]), float(w["end"])) for w in wins]
    out = []
    for r in rows:
        a = t0 + r["arrival_us"] / 1e6
        if any(s <= a < e for s, e in spans):
            out.append(r)
    return out


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def row_value(r: Mapping[str, Any], field: str) -> Optional[float]:
    """One request's value of a field, in microseconds, or None when the row
    does not have it (a request that did not finish has no times)."""
    v = r.get(FIELDS[field])
    if not _num(v):
        return None
    if field == "ntpot":
        n = r.get("output_tokens")
        return float(v) / n if _num(n) and n > 0 else None
    if field == "queue":
        gw = r.get("gateway_queue_delay_us")
        return max(float(v) - (float(gw) if _num(gw) else 0.0), 0.0)
    return float(v)


def seed_value(rows: Sequence[Mapping[str, Any]], field: str, q: float,
               unit: str = "ms") -> Optional[float]:
    """One seed's quantile of a row field, in ms or s."""
    xs = [x for x in (row_value(r, field) for r in rows) if x is not None]
    v = percentile(xs, q)
    if v is None:
        return None
    return v / 1000.0 if unit == "ms" else v / 1e6


def _r(x: Optional[float], n: int = 6) -> Optional[float]:
    return None if x is None else round(float(x), n)


def _spread(xs: Sequence[Optional[float]]) -> Optional[dict[str, Any]]:
    got = [x for x in xs if x is not None]
    if not got:
        return None
    return {"value": _r(statistics.median(got)), "low": _r(min(got)), "high": _r(max(got)),
            "seeds": len(got)}


def side(before: Sequence[Optional[float]], after: Sequence[Optional[float]]
         ) -> dict[str, Any]:
    """Before, after and the per-seed difference, each with its range."""
    pairs = [(b, a) for b, a in zip(before, after) if b is not None and a is not None]
    diffs = [a - b for b, a in pairs]
    shares = [(a - b) / b for b, a in pairs if b]
    out: dict[str, Any] = {"before": _spread(before), "after": _spread(after),
                           "difference": _spread(diffs)}
    if shares:
        out["difference_share"] = _spread(shares)
    return out


def _met(value: Optional[float], op: Optional[str], target: Any) -> Optional[str]:
    if value is None or op is None or not isinstance(target, (int, float)):
        return None
    ok = {"<": value < target, "<=": value <= target, ">": value > target,
          ">=": value >= target, "==": value == target}[op]
    return "met" if ok else "missed"


def worse(entry: Mapping[str, Any], better: Optional[str]) -> Optional[str]:
    """"yes", "maybe" or None: does the change make this worse?"""
    d = entry.get("difference")
    if not d or better not in ("lower", "higher"):
        return None
    sign = 1 if better == "lower" else -1        # a rise is bad when lower is better
    if sign * d["value"] <= 0:
        return None
    return "yes" if _signed(d, sign)[0] > 0 else "maybe"


def _signed(d: Mapping[str, Any], sign: int) -> tuple[float, float]:
    """The lowest and highest per-seed difference times `sign` (+1 when lower
    is better, -1 when higher is). Above 0 is worse, below 0 better; with
    sign -1, low and high swap."""
    a, b = sign * d["low"], sign * d["high"]
    return min(a, b), max(a, b)


def fates(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """How many requests ended each way (a row's `fate`)."""
    out: dict[str, int] = {}
    for r in rows:
        f = str(r.get("fate") or "not given")
        out[f] = out.get(f, 0) + 1
    return out


def _share_not_completed(rows: Sequence[Mapping[str, Any]]) -> Optional[float]:
    if not rows:
        return None
    return sum(1 for r in rows if r.get("fate") != COMPLETED) / len(rows)


def requests_side(b_rows: Sequence[Sequence[Mapping[str, Any]]],
                  a_rows: Sequence[Sequence[Mapping[str, Any]]]) -> dict[str, Any]:
    """The requests in the problem's windows, before and after: each seed's
    fates, and the share that did not complete (before, after, difference,
    each with its range; `worse` when it goes up)."""
    e: dict[str, Any] = {
        "what": "requests in the problem's windows that did not complete (dropped, timed "
                "out, or still queued or running at the end of the run)",
        "unit": "share", "better": "lower",
        "fates": {"before": [fates(r) for r in b_rows], "after": [fates(r) for r in a_rows]},
        **side([_share_not_completed(r) for r in b_rows],
               [_share_not_completed(r) for r in a_rows])}
    e.pop("difference_share", None)
    e["worse"] = worse(e, "lower")
    return e


def seed_preemptions(rows: Sequence[Mapping[str, Any]]) -> Optional[float]:
    """One seed's preemptions: the sum of the rows' `preemptions`, or None
    when there are no rows. BLIS leaves the field out of a row whose count
    is 0, so a row without it is a 0, not an unknown."""
    if not rows:
        return None
    return float(sum(r[PREEMPTIONS] for r in rows if _num(r.get(PREEMPTIONS))))


def preemptions_side(b_rows: Sequence[Sequence[Mapping[str, Any]]],
                     a_rows: Sequence[Sequence[Mapping[str, Any]]]) -> dict[str, Any]:
    """The preemptions of the requests in the problem's windows, before and
    after, each with its range over the seeds; `known` False when no seed
    has request rows both before and after."""
    bv = [seed_preemptions(r) for r in b_rows]
    av = [seed_preemptions(r) for r in a_rows]
    e: dict[str, Any] = {"what": "preemptions of the requests in the problem's windows (work "
                                 "vLLM redoes)", "unit": "preemptions", "better": "lower",
                         "seeds": len(b_rows), **side(bv, av)}
    e.pop("difference_share", None)
    e["known"] = e["difference"] is not None
    if not e["known"]:
        e["why"] = ("no seed of the run has requests in the problem's windows both before "
                    "and after")
    return e


def _every_seed(vals: Sequence[Optional[float]], op: Optional[str], target: Any
                ) -> Optional[str]:
    """"met" when every seed meets the target, "missed" when one does not,
    None when a seed has no value or the target can't be read."""
    if not vals or any(v is None for v in vals):
        return None
    got = [_met(v, op, target) for v in vals]
    if None in got:
        return None
    return "met" if all(x == "met" for x in got) else "missed"


def _pct(x: float) -> str:
    return f"{x * 100:.3g}%"


def build(before: Sequence[Sequence[Mapping[str, Any]]],
          after: Sequence[Sequence[Mapping[str, Any]]], *, specs: Sequence[Mapping[str, Any]],
          t0: float, wins: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """{"goals", "measures", "requests", "preemptions", "side_effects"} from
    each seed's rows (in the same seed order for before and after)."""
    b_rows = [in_windows(r, t0=t0, wins=wins) for r in before]
    a_rows = [in_windows(r, t0=t0, wins=wins) for r in after]
    reqs = requests_side(b_rows, a_rows)
    goals_out, effects = [], []
    shed = None
    if reqs["worse"]:
        b, a, d = reqs["before"], reqs["after"], reqs["difference"]
        effects.append(
            f"fewer requests complete: {_pct(a['value'])} of the requests in the problem's "
            f"windows did not complete after the change, {_pct(b['value'])} before (from "
            f"{d['low'] * 100:+.3g} to {d['high'] * 100:+.3g} points over the seeds"
            + ("" if reqs["worse"] == "yes" else "; the range also holds no change")
            + "). The time goals count only the requests that finished, so they leave these "
              "out")
        shed = ("the after run finished fewer of the requests; this value counts only the "
                "requests that finished, so a gain here can come from requests left "
                "unfinished")
    for s in specs:
        e: dict[str, Any] = {k: s.get(k) for k in ("id", "what", "metric", "target")}
        if s.get("why"):
            e.update(known=False, why=s["why"])
            goals_out.append(e)
            continue
        bv = [seed_value(r, s["field"], s["q"], s["unit"]) for r in b_rows]
        av = [seed_value(r, s["field"], s["q"], s["unit"]) for r in a_rows]
        e.update(known=True, unit=s["unit"], better=s.get("better"), read_as=s.get("read_as"),
                 **side(bv, av))
        if e["before"] is None or e["after"] is None:
            e.update(known=False, why="no simulated request in the problem's windows has this "
                                      "time, before or after")
            goals_out.append(e)
            continue
        e["result_before"] = _met(e["before"]["value"], s.get("op"), s.get("target_value"))
        e["result_after"] = _met(e["after"]["value"], s.get("op"), s.get("target_value"))
        e["before_every_seed"] = _every_seed(bv, s.get("op"), s.get("target_value"))
        e["after_every_seed"] = _every_seed(av, s.get("op"), s.get("target_value"))
        e["worse"] = worse(e, s.get("better"))
        if shed:
            e["note"] = shed
        if e["worse"]:
            d = e["difference"]
            effects.append(
                f"goal {e['id']} ({e.get('what') or e.get('metric')}) gets worse: "
                f"{e['before']['value']:g} {e['unit']} before, {e['after']['value']:g} "
                f"{e['unit']} after (difference {d['value']:+g} {e['unit']}, from "
                f"{d['low']:+g} to {d['high']:+g} over the seeds"
                + ("" if e["worse"] == "yes" else "; the range also holds no change")
                + ")")
        goals_out.append(e)
    measures = {}
    for mid, field, q in MEASURES:
        bv = [seed_value(r, field, q) for r in b_rows]
        av = [seed_value(r, field, q) for r in a_rows]
        m = dict(what=f"{WORDS[field]} p{q * 100:g}", unit="ms", better="lower", **side(bv, av))
        m["worse"] = worse(m, "lower")
        measures[mid] = m
    return {"goals": goals_out, "measures": measures, "requests": reqs,
            "preemptions": preemptions_side(b_rows, a_rows), "side_effects": effects}


# --------------------------------------------------------------------------- #
# A sweep: the best value for the finding's goal (#209, phase 6)
# --------------------------------------------------------------------------- #


def best(goal_id: Any, current: Mapping[str, Any],
         candidates: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The best value of a sweep for the finding's goal: the value whose
    median over the seeds is best by the goal's target (lower or higher).

    `current` is the before run ({"value", "words"}); each candidate is
    {"id", "value", "what", **build(...)} against that before run. A
    candidate after which fewer requests complete (requests `worse: "yes"`)
    is left out: its time goals count only the requests that finished, so
    its gain can come from requests left unfinished. On a tie the current
    value wins (no change), then the first candidate. `sure` is True when
    the best candidate's difference from the current value is on the better
    side over every seed. Never raises: when nothing can be picked, "value"
    is None and "why" says why."""
    out: dict[str, Any] = {"goal_id": goal_id, "value": None, "is_current": None}
    if not goal_id:
        out["why"] = "the finding names no goal, so there is no goal to pick the best value for"
        return out
    if not candidates:
        out["why"] = "no value tried finished its run, so there is nothing to compare"
        return out
    if goal_id == WASTE:
        return waste_best(current, candidates)
    entries = [(c, next((g for g in c.get("goals") or [] if g.get("id") == goal_id), None))
               for c in candidates]
    known = [(c, g) for c, g in entries if g is not None and g.get("known")]
    if not known:
        g0 = next((g for _c, g in entries if g is not None), None)
        out["why"] = (f"the simulator can't read goal {goal_id}: {g0.get('why')}"
                      if g0 is not None and g0.get("why") else
                      f"goal {goal_id} is not one of the pool's goals the run compared")
        return out
    better = known[0][1].get("better")
    if better not in ("lower", "higher"):
        out["why"] = f"goal {goal_id}'s target does not say whether lower or higher is better"
        return out
    unit = known[0][1].get("unit")
    sign = 1 if better == "lower" else -1
    left_out = []
    rows = [{"id": "current", "value": current.get("value"), "is_current": True,
             "goal_value": known[0][1]["before"]["value"], "entry": None}]
    for c, g in known:
        if (c.get("requests") or {}).get("worse") == "yes":
            left_out.append({"id": c.get("id"), "value": c.get("value"),
                             "why": "fewer requests complete after it, so its time goals "
                                    "leave those requests out"})
            continue
        rows.append({"id": c.get("id"), "value": c.get("value"), "is_current": False,
                     "goal_value": g["after"]["value"], "entry": (c, g)})
    top = min(rows, key=lambda r: sign * r["goal_value"])    # first wins a tie: the current
    out.update(value=top["value"], is_current=top["is_current"], id=top["id"],
               goal_value=top["goal_value"], unit=unit, better=better,
               ranked=[{"id": r["id"], "value": r["value"], "goal_value": r["goal_value"]}
                       for r in sorted(rows, key=lambda r: sign * r["goal_value"])],
               left_out=left_out,
               how=(f"the value with the {better} median of goal {goal_id} over the seeds; "
                    "a value after which fewer requests complete is left out; on a tie the "
                    "current value wins"))
    if top["entry"] is None:
        out["words"] = (f"keep the current value ({current.get('words')}): no value tried "
                        f"gives goal {goal_id} a {better} median")
        out["sure"] = None
        return out
    c, g = top["entry"]
    d = g.get("difference")
    out["difference"] = d
    # Sure: better on every seed, so even the seed range's worst end is a gain.
    out["sure"] = bool(d) and _signed(d, sign)[1] < 0
    out["side_effects"] = list(c.get("side_effects") or [])
    out["what"] = c.get("what")
    how = (f"difference {d['value']:+g} {unit}, from {d['low']:+g} to {d['high']:+g} over "
           "the seeds" + ("" if out["sure"] else "; the range also holds no gain")
           if d else "no seed has the goal both now and with it, so there is no difference "
                     "per seed and the gain is not sure")
    out["words"] = (f"{c.get('what')}: goal {goal_id} {g['before']['value']:g} {unit} now, "
                    f"{g['after']['value']:g} {unit} with it ({how})")
    return out


# --------------------------------------------------------------------------- #
# The waste sweep rule (#406, phase 4: #492)
# --------------------------------------------------------------------------- #

#: Why a goal the twin misses in the before run is not tested.
MISSED_BEFORE = ("the twin misses it on at least one seed of the before run, so a change "
                 "can't be judged against it (a known cause: the twin's TTFT runs high, as "
                 "the replay has no shared prefix)")
#: What the saving is, and what it is not.
SAVING_HOW = ("the saving is the preemptions of the requests in the problem's windows (work "
              "vLLM redoes); idle servers are counted by a \"one server fewer\" run, not by a "
              "sweep, and prefix-cache waste can't be tested yet")


def judged(candidates: Sequence[Mapping[str, Any]]
           ) -> tuple[list[str], list[dict[str, Any]]]:
    """(the IDs of the goals a waste sweep judges, the goals it does not
    test with why). A judged goal is one the simulator reads and the twin
    meets on every seed of the before run (the before run is the same for
    every candidate, so the first that knows the goal says)."""
    seen: dict[Any, Mapping[str, Any]] = {}
    for c in candidates:
        for g in c.get("goals") or []:
            gid = g.get("id")
            if gid not in seen or (g.get("known") and not seen[gid].get("known")):
                seen[gid] = g
    ids, not_tested = [], []
    for gid, g in seen.items():
        if not g.get("known"):
            why = g.get("why") or "the simulator can't read it"
        elif g.get("before_every_seed") == "met":
            ids.append(gid)
            continue
        elif g.get("before_every_seed") == "missed":
            why = MISSED_BEFORE
        else:
            why = "a seed of the before run has no value for it"
        not_tested.append({"id": gid, "what": g.get("what") or g.get("metric"), "why": why})
    return ids, not_tested


def waste_best(current: Mapping[str, Any],
               candidates: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The waste sweep rule (module doc): the value that saves most among
    those that keep every judged goal met on every seed. A candidate after
    which fewer requests complete is left out, as in best. On a tie the
    current value wins, then the first candidate. Never raises: when
    nothing can be picked, "value" is None and "why" says why."""
    ids, not_tested = judged(candidates)
    out: dict[str, Any] = {"goal_id": WASTE, "value": None, "is_current": None,
                           "judged": ids, "not_tested": not_tested, "saving_how": SAVING_HOW,
                           "how": ("the value that saves most among those that keep every "
                                   "judged goal met on every seed; a value after which "
                                   "fewer requests complete is left out; on a tie the "
                                   "current value wins")}
    if not ids:
        out["why"] = ("no service goal can be judged (none the simulator reads is met on "
                      "every seed of the before run), so nothing can be said about whether "
                      "a value is safe")
        return out
    left_out, ok = [], []
    for c in candidates:
        goals = {g.get("id"): g for g in c.get("goals") or []}
        why = None
        if (c.get("requests") or {}).get("worse") == "yes":
            why = "fewer requests complete after it, so its time goals leave those requests out"
        else:
            bad = [gid for gid in ids if (goals.get(gid) or {}).get("after_every_seed") != "met"]
            if bad:
                why = ("goal " + ", ".join(map(str, bad)) + " is not met on every seed after "
                       "it (missed on a seed, or a seed has no value)")
        if why:
            left_out.append({"id": c.get("id"), "value": c.get("value"), "why": why})
        else:
            ok.append(c)
    out["left_out"] = left_out
    if not ok:
        out["why"] = ("every value tried misses a judged goal on a seed, or finishes fewer "
                      "requests, so none is safe for the goals tested")
        return out
    counted = [c for c in ok if (c.get("preemptions") or {}).get("known")]
    if not counted:
        why = next(((c.get("preemptions") or {}).get("why") for c in ok
                    if (c.get("preemptions") or {}).get("why")),
                   "the run did not count preemptions")
        out["why"] = (f"the saving can't be counted: {why}. {SAVING_HOW[0].upper()}"
                      f"{SAVING_HOW[1:]}. So no value is picked; the fastest value is not "
                      "a stand-in")
        return out
    rows = [{"id": "current", "value": current.get("value"), "saving": 0.0, "entry": None}]
    for c in counted:
        rows.append({"id": c.get("id"), "value": c.get("value"),
                     "saving": -float(c["preemptions"]["difference"]["value"]), "entry": c})
    top = max(rows, key=lambda r: r["saving"])     # first wins a tie: the current
    out.update(value=top["value"], is_current=top["entry"] is None, id=top["id"],
               saving=top["saving"], unit="preemptions",
               ranked=[{"id": r["id"], "value": r["value"], "saving": r["saving"]}
                       for r in sorted(rows, key=lambda r: -r["saving"])])
    tested = ", ".join(map(str, ids))
    untested = ("; not tested: " + "; ".join(f"goal {x['id']} ({x['why']})"
                                             for x in not_tested)) if not_tested else ""
    if top["entry"] is None:
        out["sure"] = None
        out["words"] = (f"keep the current value ({current.get('words')}): no value tried "
                        "saves preemptions while it keeps every judged goal met on every "
                        f"seed (goals tested: {tested}{untested})")
        return out
    c = top["entry"]
    d = c["preemptions"]["difference"]
    out["difference"] = d
    out["sure"] = d["high"] < 0                    # fewer preemptions on every seed
    out["side_effects"] = list(c.get("side_effects") or [])
    out["what"] = c.get("what")
    b, a = c["preemptions"]["before"]["value"], c["preemptions"]["after"]["value"]
    out["words"] = (f"{c.get('what')}: {b:g} preemptions now, {a:g} with it (difference "
                    f"{d['value']:+g}, from {d['low']:+g} to {d['high']:+g} over the seeds"
                    + ("" if out["sure"] else "; the range also holds no saving")
                    + f"). Safe for the goals tested ({tested}): each is met on every seed "
                      f"with it{untested}")
    return out
