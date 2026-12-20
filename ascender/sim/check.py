"""The check: does the pool twin match the day it was built from? (#209)

    ascender sim check --case ID

runs the finding's pool twin (`twin/` in its study folder: built by
`ascender sim twin`, with the day's traffic from `ascender sim traffic`) in
BLIS with 5 seeds (blisrun.SEEDS, one BLIS process at a time), and
compares the simulated requests with what was measured that day, window
by window. It writes `twin/check.json`, and adds one line to
`sim/checks.jsonl` in the workspace, so each pool builds a record of how
well BLIS fits it.

**Windows.** The traffic's 5-minute windows (traffic.json `windows`).
Warm-up windows are run but not scored: only the problem's windows are.
BLIS time 0 is the start of the traffic's span (traffic.json
`span.start`); the file keeps each part of the span at its own time, so a
request that arrives at `arrival_us` is at span start + arrival_us.

**Measured** (the day's saved series, over the pool's servers; in a pool
with prefill and decode servers, its decode servers only, as the traffic
counts them, traffic._server_side):

  ttft_p50, ttft_p90   vLLM's TTFT histogram (`vllm:time_to_first_token_
                       seconds`), each window's bucket increases, read as
                       a quantile (windows.quantile), in ms
  tpot_p50, tpot_p90   vLLM's time per output token: the per-request
                       histogram (`vllm:request_time_per_output_token_
                       seconds`), else the older per-step ones; in ms
  throughput           the increase of `vllm:generation_tokens_total`
                       over the window, per second (output tokens/s)
  waiting              `vllm:num_requests_waiting`, summed over the servers
                       at each 30 s point, averaged over the window (half
                       its points at least). Not compared for a pool with
                       prefill and decode servers: the Result's rows do not
                       say which side a request waited on.

**Simulated** (each seed's Result rows, blisrun.read_result): TTFT and
TPOT are the quantiles of the rows that arrived in the window (`ttft_us`,
`tpot_us`). Throughput spreads each request's output tokens evenly from
its first token to its end (`ended_us`) and adds up what falls in the
window. Waiting adds up the time each request waited at a server, from
its arrival there (arrival + `gateway_queue_delay_us`) to its first
scheduled step (arrival + `scheduling_delay_us`; to the horizon for one
still queued then), over the window. In BLIS v0.26.0 the scheduling delay
runs from the request's arrival at the client, not at the server
(sim/engine_driver.go, `now - r.req.ArrivalTime`; result.go's comment
says otherwise), so it already holds the wait in the router's queue, and
that wait is not counted twice. Over the 5 seeds, each window gets the
median as its value and the lowest and highest as its range.

**Scores**, per measure, over the scored windows where both are known:

  level   the median relative error |simulated - measured| / measured
          (windows where measured is 0 are left out); `bias` is the same
          median with its sign (above 0: simulated runs high)
  shape   Spearman's rank correlation of simulated and measured across the
          windows: do they rise and fall in the same windows? It needs
          MIN_SHAPE windows at least, and values that change; otherwise
          the shape is not scored, and check.json says why (never a made-up
          number)

The check's scores are the worst of the measures': the highest level and
the lowest shape, each naming its measure.

**Outcome.** The owner's tolerance is cluster.yaml `guide.sim_tolerance`
({level: L, shape: S}; standing_rule.sim_tolerance). It has no default.

  passed      level <= L and shape >= S
  failed      either is outside it
  waits       no tolerance is set (or it can't be read), no TTFT measure or
              no time-per-output-token measure could be compared (LATENCY:
              the tolerance never passes a twin on throughput and waiting
              alone), or the shape could not be scored: the check is shown
              to the owner as one
              question (a blind spot `twin:check:<check_id>`, answered
              `pass` or `fail`), and it waits for that answer
  not-scored  no measure could be compared at all

The owner's answer counts for this check only: check_id is a hash of the
twin's files, the traffic, the binary and the seeds, so a rebuilt twin or
traffic is a new check. outcome() reads the answer at any time.

**Refusals.** When an engine stopped mid-run in any seed's run because it
met a behaviour BLIS does not model (the Result's `engine_refusals`), the
twin did not run as the day did: the check stops with BLIS's own cause and
writes no check.json. Running it again would refuse the same way, so it
is recorded in the study as the check's unfit record (twin.UNFIT, box
"check", with the twin's inputs and the binary; Unfit), which makes the
round's answer (cases/exits.twin_failed), as a twin or traffic that can't
represent the pool does. So is traffic with no window to score. A failure
that may pass (no binary, a timeout, a full disk) stays a CheckError: the
step is held as stuck and tried again later.

**Known gaps** check.json lists what makes the twin differ from the day for
reasons known in advance, first of all: BLIS v0.26.0 ignores a client's
`prefix_group` when the client has per-window rates, so the replay has no
shared prefix and no prefix-cache hits, which makes simulated TTFT high.

**A new BLIS release.** After the owner moves the pin, the check does not
run until `ascender sim recheck` has rerun every kept check on the new
binary and the owner said yes to what it showed (ascender/sim/recheck.py):
a check.json made with the old binary is the record the recheck compares
with, so it is not written over before then. Each line of
`sim/checks.jsonl` names the binary's sha256 (`binary_sha256`), so the
recheck can tell which binary each check used.

Runs only the pinned BLIS binary, on this computer's CPU (no GPU, no
money). It needs no go. A busy span can take many minutes (blisrun). It
holds the workspace's BLIS lock while BLIS runs (ascender/sim/lock.py):
when another check or run holds it, the check does not start.
"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import ledger
from ascender import windows as wr
from ascender.sim import blisrun as BR, facts as F, traffic as TR, twin as T

SCHEMA = "twin-check/1"
LOG_SCHEMA = "twin-check-line/1"
CHECK = "check.json"
RUNS_DIR = "check-runs"
LOG_DIR, LOG_FILE = "sim", "checks.jsonl"
#: The fewest windows a rank correlation is scored on.
MIN_SHAPE = 6
#: The owner's answer to a check that waits: a blind spot with this key.
FACT_PREFIX = "twin:check:"
ANSWERS = ("pass", "fail")
#: A gauge's window needs at least this share of its 30 s points.
GAUGE_SHARE = 0.5

TTFT = ("vllm:time_to_first_token_seconds",)
TPOT = ("vllm:request_time_per_output_token_seconds", "vllm:time_per_output_token_seconds",
        "vllm:inter_token_latency_seconds")
GEN = "vllm:generation_tokens_total"
WAITING = "vllm:num_requests_waiting"

#: The latency measures: the tolerance judges a check only when at least one
#: measure of each kind was compared.
LATENCY = (("TTFT", ("ttft_p50", "ttft_p90")),
           ("time per output token", ("tpot_p50", "tpot_p90")))

#: The measures compared, in order.
MEASURES = (
    {"id": "ttft_p50", "what": "TTFT p50", "unit": "ms", "kind": "hist", "names": TTFT, "q": 0.5},
    {"id": "ttft_p90", "what": "TTFT p90", "unit": "ms", "kind": "hist", "names": TTFT, "q": 0.9},
    {"id": "tpot_p50", "what": "time per output token p50", "unit": "ms", "kind": "hist",
     "names": TPOT, "q": 0.5},
    {"id": "tpot_p90", "what": "time per output token p90", "unit": "ms", "kind": "hist",
     "names": TPOT, "q": 0.9},
    {"id": "throughput", "what": "throughput", "unit": "output tokens/s", "kind": "counter",
     "names": (GEN,)},
    {"id": "waiting", "what": "waiting queue", "unit": "requests", "kind": "gauge",
     "names": (WAITING,)},
)

PREFIX_GAP = (f"BLIS {TR.FORMAT_REF} ignores a client's prefix_group when the client has "
              "per-window rates (inference-sim sim/workload/generator.go, "
              "generateRequestsForWindow), so the replay has no shared prefix: every prompt is "
              "computed in full, with no prefix-cache hits. This is a known cause of simulated "
              "TTFT being high")
TTFT_GAP = ("measured TTFT is vLLM's own, from when the server got the request; BLIS's is "
            "from the request's arrival, so it also holds the router's time and any wait in "
            "its flow-control queue")
WAITING_GAP = ("simulated waiting is read from the request rows: from a request's arrival at "
               "a server (its arrival plus its wait in the router's queue) to its first "
               "scheduled step (its arrival plus its scheduling delay, which BLIS counts from "
               "the arrival at the client); a request the server preempted and put back in its "
               "queue is not counted again")
THROUGHPUT_GAP = ("simulated throughput spreads each request's output tokens evenly from its "
                  "first token to its end")


class CheckError(Exception):
    """The check can't be run; the message says why."""


class Unfit(CheckError):
    """The check can't score this twin, and running it again will not change
    that: BLIS refused to model part of the twin mid-run, or the traffic
    has no window to score. Not a passing problem (a missing binary, a
    timeout, a full disk): the reason is the round's answer (cases/exits.
    twin_failed), never a stuck step. run() records it in the study
    (twin.UNFIT, box "check"), with the twin's inputs and the binary, so a
    rebuilt twin or another BLIS binary is checked again (unfit_current)."""


def note_unfit(ws: Path, case_id: str, twin: Path, day: str, why: str, *, by: str) -> None:
    """Record that the check can't score this twin (Unfit), in its study,
    tied to the twin's inputs and the pinned binary. Never raises."""
    try:
        sha = F.pinned_sha256()
    except Exception:          # noqa: BLE001 - recording never changes the outcome
        sha = ""
    T.note_unfit(ws, case_id, "check", day, why, by=by, inputs=input_files(twin),
                 binary_sha256=sha)


def unfit_current(twin: Optional[Path], doc: Mapping[str, Any]) -> bool:
    """Whether the study's "check" unfit record (note_unfit) is of the twin's
    files as they are now and the binary the lock pins now. A rebuilt twin,
    new traffic or a moved pin is checked again."""
    if twin is None or doc.get("inputs") != input_files(twin):
        return False
    try:
        pinned = F.pinned_sha256()
    except Exception:          # noqa: BLE001 - can't tell: not current
        return False
    return bool(pinned) and doc.get("binary_sha256") == pinned


# --------------------------------------------------------------------------- #
# Small numbers
# --------------------------------------------------------------------------- #


def percentile(xs: Sequence[float], q: float) -> Optional[float]:
    """The q quantile of xs, by straight lines between the sorted values."""
    s = sorted(xs)
    if not s:
        return None
    pos = q * (len(s) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _ranks(xs: Sequence[float]) -> list[float]:
    """Ranks from 1, ties given their mean rank."""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return out


def spearman(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    """Spearman's rank correlation, or None when either side does not vary."""
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    sx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    sy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if sx == 0 or sy == 0:
        return None
    return max(-1.0, min(1.0, sxy / (sx * sy)))


def _r(x: Optional[float], n: int = 4) -> Optional[float]:
    return None if x is None else round(float(x), n)


# --------------------------------------------------------------------------- #
# The twin and its traffic
# --------------------------------------------------------------------------- #


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def input_files(twin: Path) -> dict[str, str]:
    """The files the check's runs read, with their sha256."""
    return {name: _sha(Path(twin) / name) for name in (T.SCENARIO, T.ROUTER, T.FLAGS, TR.TRAFFIC)
            if (Path(twin) / name).is_file()}


def check_id(inputs: Mapping[str, str], binary_sha256: str, seeds: Sequence[int],
             horizon: int) -> str:
    """The check's ID: a hash of what its runs read, the binary and the seeds."""
    text = json.dumps({"schema": SCHEMA, "inputs": dict(sorted(inputs.items())),
                       "binary": binary_sha256, "seeds": list(seeds), "horizon_us": horizon},
                      sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _load(path: Path, what: str) -> dict[str, Any]:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CheckError(f"{what} is missing") from None
    except (OSError, ValueError) as e:
        raise CheckError(f"{what} can't be read: {e}") from None
    if not isinstance(doc, dict):
        raise CheckError(f"{what} is not a JSON object")
    return doc


def windows_of(traffic: Mapping[str, Any], day: str) -> list[dict[str, Any]]:
    """The traffic's windows: {"start", "end" (epoch s), "hhmm", "warm_up"}."""
    out = []
    for w in traffic.get("windows") or []:
        try:
            s = TR._at(day, str(w["start"]))
        except (KeyError, TR.TrafficError) as e:
            raise CheckError(f"traffic.json has a window Ascender can't read: {e}") from None
        out.append({"start": s, "end": s + TR.WINDOW_S, "hhmm": str(w["start"]),
                    "warm_up": bool(w.get("warm_up"))})
    if not out:
        raise CheckError("traffic.json has no windows")
    return out


def traffic_end_us(traffic: Mapping[str, Any]) -> int:
    """Where the traffic ends, in microseconds after BLIS time 0."""
    parts = (traffic.get("span") or {}).get("parts") or []
    try:
        return max(int(p["start_us"]) + int(p["windows"]) * TR.WINDOW_S * 1_000_000
                   for p in parts)
    except (KeyError, TypeError, ValueError):
        raise CheckError("traffic.json does not say where its parts start and end") from None


# --------------------------------------------------------------------------- #
# Measured
# --------------------------------------------------------------------------- #


def _source(series: wr.Series, names: Sequence[str], view: Any, config: Any, suffix: str
            ) -> tuple[Optional[str], Any, Optional[str], Optional[str]]:
    """(the folder, the filter, words for the servers, why none) for the first
    of `names` with saved series of the pool's servers."""
    tried = []
    for n in names:
        folder = TR._folder(n) + suffix
        if not series.files(folder):
            tried.append(f"{n}: none saved that day")
            continue
        keep, words, why = TR._server_side(series, folder, view, config)
        if keep is None:
            tried.append(f"{n}: {why}")
            continue
        if not TR._has(series, folder, keep):
            tried.append(f"{n}: none of its series is the pool's")
            continue
        return folder, keep, words, None
    return None, None, None, "; ".join(tried)


def _gauge_windows(series: wr.Series, metric: str, day: str, wins: Sequence[Mapping],
                   keep: Any) -> list[tuple[Optional[float], Optional[str]]]:
    from ascender import steps as st
    t = st.gauge_steps(series, metric, day, keep=keep, how="sum")
    arr = t.groups.get(())
    if arr is None:
        return [(None, t.why or "none of its series is the pool's")] * len(wins)
    t0 = wr.day_start(day)
    per = TR.WINDOW_S // wr.STEP_S
    out = []
    for w in wins:
        i0 = int((w["start"] - t0) // wr.STEP_S)
        vals = [arr[i] for i in range(i0, min(i0 + per, len(arr))) if arr[i] is not None]
        if len(vals) < per * GAUGE_SHARE:
            out.append((None, f"only {len(vals)} of its {per} points were saved"))
        else:
            out.append((statistics.fmean(vals), None))
    return out


def measured(ws: Path, cluster: Any, pool: Any, day: str, wins: Sequence[Mapping], *,
             pd: bool) -> dict[str, dict[str, Any]]:
    """Each measure's value in each window, from the day's saved series:
    {id: {"values": [...], "whys": [...], "from": {...}}, or {"why"} when it
    can't be read at all}."""
    from ascender import goals
    snap = Path(ws) / "snapshots" / day
    if not (snap / "series").is_dir():
        raise CheckError(f"no series are saved for {day} (snapshots/{day}/series/)")
    view = goals.pool_views(ws, day, cluster).get(pool.id)
    if view is None:
        raise CheckError(f"pool {pool.id} is not in cluster.yaml")
    series = wr.Series(snap)
    config = TR.config_roles(ws, cluster, pool, day)
    spans = [(w["start"], w["end"]) for w in wins]
    out: dict[str, dict[str, Any]] = {}
    cache: dict[tuple, Any] = {}
    for m in MEASURES:
        if m["kind"] == "gauge" and pd:
            out[m["id"]] = {"why": "not compared: the pool has prefill and decode servers, and "
                                   "the Result's rows do not say which side a request waited on"}
            continue
        suffix = "_bucket" if m["kind"] == "hist" else ""
        folder, keep, words, why = _source(series, m["names"], view, config, suffix)
        if folder is None:
            out[m["id"]] = {"why": f"no measured value: {why}"}
            continue
        name = next(n for n in m["names"] if TR._folder(n) + suffix == folder)
        src = {"metric": name, "file": f"snapshots/{day}/series/{folder}/", "over": words}
        if name != m["names"][0] and m["kind"] == "hist":
            src["note"] = (f"{m['names'][0]} is not saved for the pool, so {name} is used: it "
                           "times each step between tokens, not each request's mean")
        vals: list[Optional[float]] = []
        whys: list[Optional[str]] = []
        if m["kind"] == "gauge":
            for v, why in _gauge_windows(series, name, day, wins, keep):
                vals.append(v)
                whys.append(why)
        else:
            key = (m["kind"], folder)
            if key not in cache:
                cache[key] = TR._row(TR._table("bucket" if m["kind"] == "hist" else "counter",
                                               series, folder, day, spans, keep), len(spans))
            row, why = cache[key]
            if row is None:
                out[m["id"]] = {"why": f"no measured value: {name}: {why}", "from": src}
                continue
            for r in row:
                if not r.known:
                    vals.append(None)
                    whys.append(f"not read: {r.why or r.missing}")
                elif m["kind"] == "counter":
                    vals.append(r.value / TR.WINDOW_S)
                    whys.append(None)
                else:
                    q = wr.quantile(r.value, m["q"]) if r.value else None
                    vals.append(None if q is None else q * 1000.0)
                    whys.append(None if q is not None else "no request in this window")
        out[m["id"]] = {"values": vals, "whys": whys, "from": src}
    return out


# --------------------------------------------------------------------------- #
# Simulated
# --------------------------------------------------------------------------- #


def _spread(acc: list[float], index: Mapping[int, int], day0: float, a: float, b: float,
            amount: float) -> None:
    """Add `amount`, spread evenly over [a, b), to the windows it falls in."""
    w = TR.WINDOW_S
    if b <= a:
        i = index.get(int(math.floor((a - day0) / w)))
        if i is not None:
            acc[i] += amount
        return
    for k in range(int(math.floor((a - day0) / w)), int(math.floor((b - day0) / w)) + 1):
        i = index.get(k)
        if i is None:
            continue
        s = day0 + k * w
        ov = min(b, s + w) - max(a, s)
        if ov > 0:
            acc[i] += amount * ov / (b - a)


def seed_values(rows: Sequence[Mapping[str, Any]], *, t0: float, day0: float,
                wins: Sequence[Mapping], horizon_us: int) -> dict[str, list[Optional[float]]]:
    """One seed's value of each measure in each window (see the module doc)."""
    w = TR.WINDOW_S
    index = {int(math.floor((x["start"] - day0) / w)): i for i, x in enumerate(wins)}
    n = len(wins)
    ttft: list[list[float]] = [[] for _ in range(n)]
    tpot: list[list[float]] = [[] for _ in range(n)]
    tokens, waited = [0.0] * n, [0.0] * n
    for r in rows:
        a = t0 + r["arrival_us"] / 1e6
        i = index.get(int(math.floor((a - day0) / w)))
        ttft_us, tpot_us = r.get("ttft_us"), r.get("tpot_us")
        if i is not None and isinstance(ttft_us, (int, float)):
            ttft[i].append(ttft_us / 1000.0)
        if i is not None and isinstance(tpot_us, (int, float)):
            tpot[i].append(tpot_us / 1000.0)
        ended = r.get("ended_us")
        end = t0 + ended / 1e6 if isinstance(ended, (int, float)) else None
        out_tokens = r.get("output_tokens") or 0
        if isinstance(ttft_us, (int, float)) and out_tokens > 0:
            first = a + ttft_us / 1e6
            e2e = r.get("e2e_us")
            last = end if end is not None else (a + e2e / 1e6 if isinstance(e2e, (int, float))
                                                else first)
            _spread(tokens, index, day0, first, max(first, last), float(out_tokens))
        gw = r.get("gateway_queue_delay_us") or 0
        sd = r.get("scheduling_delay_us")
        s = a + gw / 1e6
        if isinstance(sd, (int, float)):
            e = a + sd / 1e6        # from the client's arrival: it holds gw already
        elif r.get("fate") == "queued_at_horizon":
            e = end if end is not None else t0 + horizon_us / 1e6
        else:
            continue
        if e > s:
            _spread(waited, index, day0, s, e, e - s)
    return {"ttft_p50": [percentile(x, 0.5) for x in ttft],
            "ttft_p90": [percentile(x, 0.9) for x in ttft],
            "tpot_p50": [percentile(x, 0.5) for x in tpot],
            "tpot_p90": [percentile(x, 0.9) for x in tpot],
            "throughput": [x / w for x in tokens],
            "waiting": [x / w for x in waited]}


def simulated(runs: Sequence[BR.SeedRun], **kw: Any) -> dict[str, list[Optional[dict]]]:
    """Each measure's value in each window over the seeds: {"value" (the
    median), "low", "high", "seeds"}, or None when no seed gives one."""
    per = [seed_values(r.rows, **kw) for r in runs]
    out: dict[str, list[Optional[dict]]] = {}
    for m in MEASURES:
        col = []
        for i in range(len(kw["wins"])):
            xs = [p[m["id"]][i] for p in per if p[m["id"]][i] is not None]
            col.append({"value": statistics.median(xs), "low": min(xs), "high": max(xs),
                        "seeds": len(xs)} if xs else None)
        out[m["id"]] = col
    return out


def build_metrics(meas: Mapping[str, Mapping[str, Any]],
                  sim: Mapping[str, Sequence[Optional[Mapping[str, Any]]]],
                  scored: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """check.json's `metrics`: each measure's measured and simulated value in
    each scored window, and its scores (`meas` as measured() gives it, `sim`
    as simulated() does)."""
    metrics: dict[str, Any] = {}
    for m in MEASURES:
        got = meas[m["id"]]
        mv = got.get("values") or [None] * len(scored)
        sv = sim[m["id"]]
        entry: dict[str, Any] = {"what": m["what"], "unit": m["unit"]}
        if "why" in got:
            entry["why"] = got["why"]
        if got.get("from"):
            entry["measured_from"] = got["from"]
        sc = score(mv, [None if x is None else x["value"] for x in sv])
        entry.update({k: _r(v) if isinstance(v, float) else v for k, v in sc.items()})
        if "why" in got:
            entry.pop("level_why", None)
            entry.pop("shape_why", None)
        entry["windows"] = [
            {"start": w["hhmm"], "measured": _r(mv[i], 6),
             **({"measured_why": got["whys"][i]} if got.get("whys") and got["whys"][i] else {}),
             "simulated": None if sv[i] is None else _r(sv[i]["value"], 6),
             "low": None if sv[i] is None else _r(sv[i]["low"], 6),
             "high": None if sv[i] is None else _r(sv[i]["high"], 6),
             "seeds": 0 if sv[i] is None else sv[i]["seeds"]}
            for i, w in enumerate(scored)]
        metrics[m["id"]] = entry
    return metrics


def measured_of(doc: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The measured side of a check.json, as measured() gave it: what was
    measured on the day does not change with the BLIS binary, so a recheck
    (ascender/sim/recheck.py) compares the new runs with these numbers."""
    out: dict[str, dict[str, Any]] = {}
    metrics = doc.get("metrics") if isinstance(doc.get("metrics"), Mapping) else {}
    for m in MEASURES:
        entry = metrics.get(m["id"])
        if not isinstance(entry, Mapping):
            out[m["id"]] = {"why": "no measured value: the old check.json does not list it"}
            continue
        src = entry.get("measured_from")
        if "why" in entry:
            out[m["id"]] = {"why": entry["why"], **({"from": src} if src else {})}
            continue
        wins = [w for w in entry.get("windows") or [] if isinstance(w, Mapping)]
        out[m["id"]] = {"values": [w.get("measured") for w in wins],
                        "whys": [w.get("measured_why") for w in wins],
                        **({"from": src} if src else {})}
    return out


# --------------------------------------------------------------------------- #
# Scores
# --------------------------------------------------------------------------- #


def score(meas: Sequence[Optional[float]], sim: Sequence[Optional[float]]) -> dict[str, Any]:
    """One measure's level, bias and shape over the windows (see the module
    doc), each None with why when it can't be scored."""
    pairs = [(m, s) for m, s in zip(meas, sim) if m is not None and s is not None]
    rel = [((s - m) / m) for m, s in pairs if m > 0]
    out: dict[str, Any] = {"windows": len(pairs), "level": None, "bias": None, "shape": None}
    if rel:
        out["level"] = statistics.median(abs(x) for x in rel)
        out["bias"] = statistics.median(rel)
    else:
        out["level_why"] = ("no window with both values has a measured value above 0"
                            if pairs else "no window has both a measured and a simulated value")
    if len(pairs) < MIN_SHAPE:
        out["shape_why"] = (f"only {len(pairs)} windows have both values; a rank correlation "
                            f"needs at least {MIN_SHAPE}")
    elif len({m for m, _s in pairs}) == 1:
        out["shape_why"] = ("the measured value is the same in every window, so there is no "
                            "rise and fall to follow")
    elif len({s for _m, s in pairs}) == 1:
        out["shape_why"] = ("the simulated value is the same in every window, so a rank "
                            "correlation can't be read")
    else:
        out["shape"] = spearman([m for m, _s in pairs], [s for _m, s in pairs])
    return out


def scores(metrics: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The check's scores: the worst level and the worst shape of the measures."""
    levels = [(v["level"], k) for k, v in metrics.items() if v.get("level") is not None]
    shapes = [(v["shape"], k) for k, v in metrics.items() if v.get("shape") is not None]
    out: dict[str, Any] = {
        "level": None, "level_measure": None, "shape": None, "shape_measure": None,
        "how": ("level is the highest of the measures' levels, and shape the lowest of their "
                "shapes: the check is as good as its worst measure"),
        "not_scored": {k: "; ".join(x for x in (v.get("why"), v.get("level_why"),
                                                v.get("shape_why")) if x)
                       for k, v in metrics.items()
                       if v.get("level") is None or v.get("shape") is None}}
    if levels:
        out["level"], out["level_measure"] = max(levels)
    if shapes:
        out["shape"], out["shape_measure"] = min(shapes)
    out["latency_not_compared"] = [
        what for what, ids in LATENCY
        if not any((metrics.get(k) or {}).get("level") is not None for k in ids)]
    return out


def judge(sc: Mapping[str, Any], tol: Mapping[str, Any]) -> tuple[str, str]:
    """(outcome, why) from the scores and the owner's tolerance."""
    from ascender import standing_rule as SR
    if sc["level"] is None:
        return "not-scored", "no measure could be compared, so the twin is not scored"
    if not tol.get("set"):
        return "waits", (f"{SR.tolerance_text(tol)} in cluster.yaml (guide.sim_tolerance), "
                         "so you judge this check")
    missing = sc.get("latency_not_compared", [what for what, _ids in LATENCY])
    if missing:
        return "waits", (f"no {' and no '.join(missing)} measure could be compared (check.json "
                         "says why), so the tolerance can't judge the twin on its other "
                         "measures; you do")
    if sc["shape"] is None:
        return "waits", ("the shape could not be scored on any measure, so the tolerance can't "
                         "judge it; you do")
    off = []
    if sc["level"] > tol["level"]:
        off.append(f"level {sc['level']:.0%} ({sc['level_measure']}) is over {tol['level']:.0%}")
    if sc["shape"] < tol["shape"]:
        off.append(f"shape {sc['shape']:.2f} ({sc['shape_measure']}) is under "
                   f"{tol['shape']:g}")
    if off:
        return "failed", "; ".join(off)
    return "passed", (f"level {sc['level']:.0%} and shape {sc['shape']:.2f} are within "
                      f"{SR.tolerance_text(tol)}")


# --------------------------------------------------------------------------- #
# The owner's answer
# --------------------------------------------------------------------------- #


def fact_key(cid: str) -> str:
    return FACT_PREFIX + cid


def owner_answer(case: Mapping[str, Any], cid: str) -> Optional[dict[str, Any]]:
    """The owner's latest answer to this check: {"answer": pass | fail |
    unknown | None (not understood), "who", "value"}, or None."""
    for f in reversed(case.get("supplied_facts") or []):
        if f.get("key") != fact_key(cid):
            continue
        if f.get("choice") == "unknown":
            return {"answer": "unknown", "who": f.get("who"), "value": None}
        v = str(f.get("value") or "").strip().lower()
        return {"answer": v if v in ANSWERS else None, "who": f.get("who"), "value": v}
    return None


def outcome(case: Mapping[str, Any], doc: Mapping[str, Any]) -> dict[str, Any]:
    """The check's outcome now: {"outcome", "by" (tolerance | owner | None),
    "why"}, with the owner's answer read for a check that waits."""
    out = {"outcome": doc.get("outcome"), "by": doc.get("decided_by"), "why": doc.get("why")}
    if doc.get("outcome") != "waits":
        return out
    ans = owner_answer(case, str(doc.get("check_id")))
    if ans is None:
        return out
    who = ans.get("who") or "the owner"
    if ans["answer"] == "pass":
        return {"outcome": "passed", "by": "owner", "why": f"{who} judged that the twin matches"}
    if ans["answer"] == "fail":
        return {"outcome": "failed", "by": "owner",
                "why": f"{who} judged that the twin does not match"}
    if ans["answer"] == "unknown":
        return {"outcome": "failed", "by": "owner",
                "why": f"{who} could not tell whether the twin matches, so it does not pass"}
    return dict(out, why=f"{out['why']}; the answer given ({ans['value']!r}) is not pass or "
                         "fail, so it still waits")


def _question(doc: Mapping[str, Any], rel: str) -> str:
    sc = doc["scores"]
    lines = [f"The pool twin of {doc['pool_id']} was run on its traffic of {doc['day']} with "
             f"{len(doc['seeds'])} seeds, and compared with what was measured that day over "
             f"{doc['windows']['scored']} windows of 5 minutes.",
             f"- Level (the median error; the worst measure): {sc['level']:.0%}, "
             f"{sc['level_measure']}.",
             ("- Shape (rank correlation; the worst measure): "
              f"{sc['shape']:.2f}, {sc['shape_measure']}." if sc["shape"] is not None
              else "- Shape: not scored (check.json says why).")]
    for k, v in doc["metrics"].items():
        if v.get("level") is not None:
            lines.append(f"  - {v['what']}: level {v['level']:.0%}, simulated "
                         f"{'higher' if (v.get('bias') or 0) > 0 else 'lower'} by "
                         f"{abs(v.get('bias') or 0):.0%} in the median window"
                         + (f", shape {v['shape']:.2f}" if v.get("shape") is not None else ""))
        else:
            lines.append(f"  - {v['what']}: not compared")
    lines.append(f"- Why you are asked: {doc['why']}.")
    lines.append(f"- Known gaps: {doc['known_gaps'][0]}.")
    lines.append(f"Each window's measured and simulated values are in {rel}.")
    lines.append("Does the twin match the day well enough to answer what-if questions about "
                 "this pool? Answer the value `pass` or `fail`. To have Ascender judge checks "
                 "by itself, set guide.sim_tolerance in cluster.yaml (for example "
                 "{level: 0.25, shape: 0.7}).")
    return "\n".join(lines)


def ask(ws: Path, case_id: str, doc: Mapping[str, Any], rel: str, *, by: str
        ) -> dict[str, Any]:
    """Show a check that waits to the owner: one blind-spot question, once.
    {"state": "asked" | "waits" | "not-asked", "item", "key", "why"}."""
    from ascender.cases import stages, store
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    key = fact_key(str(doc["check_id"]))
    open_ = [b for b in case.get("blind_spots") or [] if b.get("key") == key
             and not b.get("answered")]
    if open_:
        return {"state": "waits", "item": open_[-1]["item_id"], "key": key}
    if case.get("status") != "open":
        return {"state": "not-asked", "item": None, "key": key,
                "why": "the finding is done, so nobody is asked"}
    path, evs = stages.ask_value(
        ws, case, key=key, question=_question(doc, rel),
        why="a twin that does not match its day gives no what-if answer, and no tolerance "
            "lets Ascender judge this check by itself", by=by, about_twin=True)
    q.save(case)
    q.add_events(case_id, evs)
    return {"state": "asked", "item": path.stem, "key": key}


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #


def current(twin: Path, day: Optional[str] = None
            ) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """(check.json, None) when it was made from the twin's files as they are
    now, with the BLIS binary the lock pins now, and (when `day` is given:
    the finding's problem day, its baseline) of that day; (None, why)
    otherwise. A check made with another binary says nothing about the
    pinned one, so after the pin moves the check is due again (plan
    decision 4: every run stands on a check of the binary it runs). A check
    of another day says nothing about the problem's day (plan decision 3:
    the twin is of the problem's day), as after a re-baseline."""
    p = Path(twin) / CHECK
    if not p.is_file():
        return None, f"no {CHECK} in the twin folder: run `ascender sim check`"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, f"{CHECK} can't be read: {e}"
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None, f"{CHECK} is not a {SCHEMA} file"
    if day is not None and doc.get("day") != day:
        return None, (f"{CHECK} is of {doc.get('day')}, and the finding's problem day is "
                      f"{day}: the twin is built again for {day} first")
    if doc.get("inputs") != input_files(twin):
        return None, (f"the twin or its traffic changed since {CHECK} was written: run "
                      "`ascender sim check` again")
    made = str((doc.get("blis") or {}).get("binary_sha256") or "")
    pinned = F.pinned_sha256()
    if not made or made != pinned:
        return None, (f"{CHECK} was made with BLIS binary {made[:12] or '(not named)'}, and "
                      f"the lock now pins {pinned[:12] or '(none)'}: run `ascender sim check` "
                      "again on the pinned binary")
    return doc, None


def log_path(ws: Path) -> Path:
    return Path(ws) / LOG_DIR / LOG_FILE


def read_log(ws: Path) -> list[dict[str, Any]]:
    p = log_path(ws)
    if not p.is_file() or p.is_symlink():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def append_log(ws: Path, line: Mapping[str, Any]) -> bool:
    """Add the check's line to sim/checks.jsonl. Safe to run twice: a check
    (check_id) already there is not added again (False). The file is
    written whole, temp then rename, so a reader never sees half a line."""
    from detectors.core import files
    p = log_path(ws)
    if p.is_symlink():
        raise CheckError(f"{LOG_DIR}/{LOG_FILE} is a symlink; not written")
    if any(r.get("check_id") == line["check_id"] for r in read_log(ws)):
        return False
    old = p.read_text(encoding="utf-8") if p.is_file() else ""
    body = old if not old or old.endswith("\n") else old + "\n"
    p.parent.mkdir(parents=True, exist_ok=True)
    files.atomic_write_text(p, body + json.dumps(dict(line), sort_keys=True) + "\n")
    return True


def _rel(ws: Path, p: Path) -> str:
    try:
        return Path(p).relative_to(Path(ws)).as_posix()
    except ValueError:
        return str(p)


# --------------------------------------------------------------------------- #
# Run
# --------------------------------------------------------------------------- #


def known_gaps(traffic: Mapping[str, Any], metrics: Mapping[str, Any], pd: bool,
               runs: Sequence[BR.SeedRun]) -> list[str]:
    gaps = [PREFIX_GAP]
    hr = (traffic.get("prefix") or {}).get("hit_rate")
    if isinstance(hr, (int, float)):
        gaps[0] += f" (the measured prefix-cache hit rate over the span was {hr:.0%})"
    gaps += [TTFT_GAP, THROUGHPUT_GAP]
    if not pd:
        gaps.append(WAITING_GAP)
    else:
        gaps.append("the pool has prefill and decode servers: measured values are its decode "
                    "servers' own")
    notes = {(v.get("from") or {}).get("note") for v in metrics.values()} - {None}
    gaps += sorted(notes)
    for what in ("timed_out", "dropped", "queued_at_horizon", "in_flight_at_horizon"):
        n = [r.requests.get(what) for r in runs]
        n = [sum(x.values()) if isinstance(x, Mapping) else (x or 0) for x in n]
        if not any(n):
            continue
        counts = f"{', '.join(str(x) for x in n)} over the seeds"
        if what in ("timed_out", "dropped"):
            gaps.append(f"some simulated requests were {what.replace('_', ' ')} ({counts}), so "
                        "they give no latency")
        else:
            gaps.append(f"some simulated requests were still "
                        f"{'queued' if what == 'queued_at_horizon' else 'running'} at the "
                        f"horizon ({counts}), so they give no full latency: the slowest "
                        "requests are left out, and simulated TTFT and time per output token "
                        "may run low")
    return gaps


def refusals_text(runs: Sequence[BR.SeedRun]) -> Optional[str]:
    """BLIS's own words for the engines that stopped mid-run (the Results'
    engine_refusals), or None when every engine ran to the horizon."""
    seen: dict[tuple, list[int]] = {}
    dropped: dict[tuple, int] = {}
    for r in runs:
        for x in r.refusals:
            key = (str(x.get("member") or "a server"), str(x.get("pool") or ""),
                   str(x.get("cause") or "no cause given"))
            seen.setdefault(key, []).append(r.seed)
            d = x.get("dropped_requests")
            dropped[key] = dropped.get(key, 0) + (d if isinstance(d, int) else 0)
    if not seen:
        return None
    parts = [f"{member}{f' ({pool})' if pool else ''} stopped with seed"
             f"{'s' if len(seeds) > 1 else ''} {', '.join(map(str, seeds))}: {cause} "
             f"({dropped[(member, pool, cause)]} requests dropped)"
             for (member, pool, cause), seeds in seen.items()]
    return ("BLIS refused to model part of the twin: an engine met a behaviour BLIS does not "
            "model and stopped mid-run, so the twin did not run as the day did: "
            + "; ".join(parts))


def run(ws: Path, case_id: str, *, binary: Path, by: str = "ascender sim check",
        timeout: float = BR.TIMEOUT_S, popen: Any = None) -> dict[str, Any]:
    """Run the check. Returns {"check": path, "doc": check.json, "asked": ...}.
    Raises CheckError when it can't run (no twin or traffic, a twin BLIS
    refused, BLIS failed), with why; nothing is written then."""
    from ascender import standing_rule as SR
    from ascender.cases import store
    from detectors.core import files, scope
    ws = Path(ws)
    try:
        case = store.LocalWorkQueue(ws).get(case_id)
    except (store.CaseError, OSError, ValueError, KeyError) as e:
        raise CheckError(f"finding {case_id}: {e}") from None
    study = T.study_of(ws, case)
    twin = T.found(study)
    if twin is None:
        raise CheckError(f"{case_id} has no pool twin: build it first (`ascender sim twin "
                         f"--case {case_id} --day D`)")
    rec = _load(twin / T.RECORD, f"{_rel(ws, twin / T.RECORD)}")
    if not (twin / TR.TRAFFIC).is_file():
        raise CheckError(f"the twin has no traffic: build it first (`ascender sim traffic "
                         f"--case {case_id} --day {rec.get('day')}`)")
    traffic = _load(twin / TR.RECORD, f"{_rel(ws, twin / TR.RECORD)}")
    day = str(rec.get("day"))
    if traffic.get("day") != day:
        raise CheckError(f"the twin is of {day} and its traffic of {traffic.get('day')}; build "
                         "both for one day")
    if not (rec.get("check") or {}).get("valid"):
        raise CheckError("BLIS did not accept the twin when it was built (twin.json `check`); "
                         "build it again (`ascender sim twin`) until it does")
    try:
        cluster = scope.load_cluster(ws / "cluster.yaml")
        pool = cluster.pool(str(case["pool_id"]))
    except scope.ScopeError as e:
        raise CheckError(str(e)) from None
    if rec.get("pool_id") != pool.id:
        raise CheckError(f"the twin is of pool {rec.get('pool_id')}, the finding of {pool.id}")
    try:
        flags = json.loads((twin / T.FLAGS).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CheckError(f"{T.FLAGS} can't be read: {e}") from None

    wins = windows_of(traffic, day)
    scored = [w for w in wins if not w["warm_up"]]
    if not scored:
        why = "traffic.json marks every window as warm-up, so nothing is scored"
        note_unfit(ws, case_id, twin, day, why, by=by)
        raise Unfit(why)
    pd = "prefill" in (rec.get("servers") or {})
    meas = measured(ws, cluster, pool, day, scored, pd=pd)

    from ascender.sim import recheck as RC
    gate = RC.gate(ws)
    if gate["state"] != "ok":
        # The twin's check.json may be the record of the old binary; the
        # recheck keeps it before a new check is written over it.
        raise CheckError(gate["why"])
    pin = F.pin()
    sha = F.pinned_sha256(pin)
    horizon = BR.horizon_us(traffic_end_us(traffic))
    inputs = input_files(twin)
    cid = check_id(inputs, sha, BR.SEEDS, horizon)
    kw = {} if popen is None else {"popen": popen}
    runner = BR.Runner(Path(binary), twin, twin / RUNS_DIR, horizon=horizon, flags=flags,
                       timeout=timeout, **kw)
    from ascender.sim import lock as LK
    try:
        with LK.hold(ws, f"the check of {case_id}") as held:
            runs = runner.run()
    except BR.TooBig as e:
        raise CheckError(f"{e}. For this finding: `ascender sim traffic --case {case_id} --day "
                         f"{day} --max-requests {e.fits}`, then the check again") from None
    except (BR.RunError, LK.Busy) as e:
        raise CheckError(str(e)) from None
    refused = refusals_text(runs)
    if refused:
        # The same twin, traffic and binary refuse the same way every time:
        # the round's answer, not a step to try again each day.
        why = f"{refused}. Nothing is scored; BLIS's logs are in {_rel(ws, twin / RUNS_DIR)}"
        note_unfit(ws, case_id, twin, day, why, by=by)
        raise Unfit(why)

    t0 = TR._at(day, str((traffic.get("span") or {}).get("start")))
    sim = simulated(runs, t0=t0, day0=wr.day_start(day), wins=scored, horizon_us=horizon)
    metrics = build_metrics(meas, sim, scored)
    sc = scores(metrics)
    tol = SR.sim_tolerance(ws)
    result, why = judge(sc, tol)
    reqs = sum(len(r.rows) for r in runs)
    secs = sum(r.seconds for r in runs)
    doc: dict[str, Any] = {
        "schema": SCHEMA, "check_id": cid, "case_id": case_id, "pool_id": pool.id,
        "namespace": pool.namespace, "day": day, "checked_at": ledger.now_text(),
        "checked_by": by,
        "blis": {"ref": pin.get("ref"), "commit": pin.get("commit"),
                 "binary_sha256": sha},
        "inputs": inputs, "seeds": list(BR.SEEDS), "horizon_us": horizon,
        "drain_seconds": BR.DRAIN_S,
        "runs": [r.summary() for r in runs],
        "speed": {"requests": reqs, "seconds": round(secs, 3),
                  "requests_per_second": round(reqs / secs, 3) if secs > 0 else None,
                  "how": "the request rows of every seed over the wall time of every run, on "
                         "this computer"},
        "traffic_requests": traffic.get("requests"),
        "windows": {"scored": len(scored), "warm_up": len(wins) - len(scored),
                    "window_seconds": TR.WINDOW_S,
                    "how": "the traffic's 5-minute windows; warm-up windows are run, not "
                           "scored. BLIS time 0 is the span's start "
                           f"({(traffic.get('span') or {}).get('start')} UTC)"},
        "metrics": metrics, "scores": dict(sc, min_shape_windows=MIN_SHAPE),
        "tolerance": tol, "outcome": result,
        "decided_by": "tolerance" if result in ("passed", "failed") else None, "why": why,
        "known_gaps": known_gaps(traffic, meas, pd, runs),
        "asked": None}
    path = twin / CHECK
    asked = None
    if result == "waits":
        now = outcome(case, doc)
        if now["outcome"] != "waits":
            doc.update(outcome=now["outcome"], decided_by=now["by"], why=now["why"])
        else:
            try:
                asked = ask(ws, case_id, doc, _rel(ws, path), by=by)
            except (ValueError, OSError) as e:   # StageError, InboxError: the check stands
                asked = {"state": "not-asked", "item": None, "key": fact_key(cid),
                         "why": f"the question could not be written: {e}"}
            doc["asked"] = asked
    files.atomic_write_text(path, json.dumps(doc, indent=1, default=str) + "\n")
    append_log(ws, log_line(doc))
    T.clear_unfit(study, "check")
    return {"case_id": case_id, "check": str(path), "doc": doc, "asked": asked,
            "lock": held.get("took_over")}


def log_line(doc: Mapping[str, Any]) -> dict[str, Any]:
    """The check's line in sim/checks.jsonl, from its check.json."""
    sc, tol, blis = doc["scores"], doc.get("tolerance") or {}, doc.get("blis") or {}
    line = {
        "schema": LOG_SCHEMA, "check_id": doc["check_id"], "case_id": doc["case_id"],
        "pool_id": doc["pool_id"], "day": doc["day"], "checked_at": doc["checked_at"],
        "blis": blis.get("ref"), "binary_sha256": blis.get("binary_sha256"),
        "seeds": list(doc["seeds"]), "windows": doc["windows"]["scored"],
        "level": _r(sc["level"]), "level_measure": sc["level_measure"],
        "shape": _r(sc["shape"]), "shape_measure": sc["shape_measure"],
        "measures": {k: {"level": v.get("level"), "bias": v.get("bias"),
                         "shape": v.get("shape")} for k, v in doc["metrics"].items()},
        "tolerance": {k: tol.get(k) for k in ("set", "level", "shape")},
        "outcome": doc["outcome"], "decided_by": doc["decided_by"]}
    if doc.get("recheck"):
        line["recheck_of"] = doc["recheck"].get("of")
    return line
